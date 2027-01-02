"""Shared test setup: a fresh database per run, and two owners, Asha and Bilal."""

import hashlib
import hmac
import json
import time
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
PASSWORD = "correct horse battery"

OWNER_TABLES = [
    "sessions",
    "switch_reports",
    "owner_state",
    "devices",
    "events",
    "event_conflicts",
    "derive_tasks",
    "event_phrases",
    "memories",
    "memory_sources",
    "answers",
    "answer_citations",
    "entity_links",
    "erase_audit",
    "erased_event_keys",
    "erase_requests",
    "export_jobs",
    "export_chunks",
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


def new_email() -> str:
    return f"{uuid4()}@example.com"


async def sign_up(client: httpx.AsyncClient, email: str) -> dict[str, str]:
    """Creates an account and returns the header that signs its requests in."""
    reply = await client.post("/v1/signup", json={"email": email, "password": PASSWORD})
    assert reply.status_code == 201
    return {"Authorization": f"Bearer {reply.json()['token']}"}


def find_word(admin: SyncConnection, word: str) -> list[str]:
    """Every table that still holds this word, in any column."""
    tables = admin.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall()
    found = []
    for (table,) in tables:
        query = sql.SQL("SELECT count(*) FROM {0} WHERE {0}::text ILIKE %s").format(
            sql.Identifier(table)
        )
        if admin.execute(query, (f"%{word}%",)).fetchone() != (0,):
            found.append(table)
    return found


@pytest.fixture
async def pool(app_connection_string: str) -> AsyncIterator[db.Pool]:
    async with db.create_pool(app_connection_string) as opened:
        yield opened


async def someone_is_waiting(pool: db.Pool) -> bool:
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT count(*) FROM pg_locks JOIN pg_database ON pg_database.oid = database"
            " WHERE datname = current_database() AND locktype = 'advisory' AND NOT granted"
        )
        return await cursor.fetchone() != (0,)


def make_event(event_id: str, **changes: object) -> dict[str, object]:
    event: dict[str, object] = {
        "eventId": event_id,
        "sequence": 1,
        "capturedAt": "2026-06-01T18:20:00+05:30",
        "text": "I decided to take the Pune job.",
    }
    return event | changes


@dataclass
class Wearable:
    """A registered device. It signs requests itself, following DESIGN.md and not our own code."""

    client: httpx.AsyncClient
    owner: dict[str, str]
    id: str
    secret: str

    def sign(self, method: str, path: str, body: bytes, seconds_ago: int = 0) -> dict[str, str]:
        timestamp = int(time.time()) - seconds_ago
        text = f"{method}\n{path}\n{self.id}\n{timestamp}\n{hashlib.sha256(body).hexdigest()}"
        signature = hmac.new(self.secret.encode(), text.encode(), hashlib.sha256).hexdigest()
        return {
            "Authorization": f"Gawah-HMAC device={self.id}, ts={timestamp}, sig={signature}"
        }

    async def send(
        self, method: str, path: str, content: object, seconds_ago: int = 0
    ) -> httpx.Response:
        body = json.dumps(content).encode()
        headers = self.sign(method, path, body, seconds_ago)
        return await self.client.request(method, path, content=body, headers=headers)

    async def switch(self, state: str, version: int | None = None) -> httpx.Response:
        change = {"state": state} if version is None else {"state": state, "version": version}
        return await self.send("PUT", f"/v1/devices/{self.id}/switch", change)

    async def upload(self, *events: object) -> httpx.Response:
        return await self.send("POST", "/v1/events:batch", {"events": events})


async def register_device(client: httpx.AsyncClient, owner: dict[str, str]) -> Wearable:
    reply = await client.post("/v1/devices", headers=owner)
    assert reply.status_code == 201
    return Wearable(client, owner, reply.json()["deviceId"], reply.json()["secret"])


@dataclass(frozen=True)
class Owner:
    """The IDs of one owner who has a single row in every table."""

    user: UUID = field(default_factory=uuid4)
    device: UUID = field(default_factory=uuid4)
    memory: UUID = field(default_factory=uuid4)
    answer: UUID = field(default_factory=uuid4)
    entity: UUID = field(default_factory=uuid4)
    export: UUID = field(default_factory=uuid4)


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
            "INSERT INTO devices (user_id, id, registered_at) VALUES (%s, %s, now())",
            (owner.user, owner.device),
        )
        admin.execute(
            "INSERT INTO switch_reports (user_id, device_id, version, switch_on, reported_at)"
            " VALUES (%s, %s, 0, false, now())",
            (owner.user, owner.device),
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
            "INSERT INTO event_conflicts (user_id, device_id, event_id, fingerprint, seen_at)"
            " VALUES (%s, %s, 'e-1', %s, now())",
            (owner.user, owner.device, b"another fingerprint"),
        )
        admin.execute(
            "INSERT INTO derive_tasks (user_id, event_pk) VALUES (%s, %s)", (owner.user, event_pk)
        )
        admin.execute(
            "INSERT INTO event_phrases (user_id, event_pk, place, normalised, normalised_hash)"
            " VALUES (%s, %s, 0, 'i decided to take the job', %s)",
            (owner.user, event_pk, b"hash"),
        )
        admin.execute(
            "INSERT INTO memories (user_id, id, kind) VALUES (%s, %s, 'DECISION')",
            (owner.user, owner.memory),
        )
        admin.execute(
            "INSERT INTO memory_sources (user_id, memory_id, event_pk, place)"
            " VALUES (%s, %s, %s, 0)",
            (owner.user, owner.memory, event_pk),
        )
        admin.execute(
            "INSERT INTO answers (user_id, id, question, asked_at, utc_offset_minutes, status,"
            " more_found, still_building)"
            " VALUES (%s, %s, 'What did I decide?', now(), 330, 'ANSWERED', false, false)",
            (owner.user, owner.answer),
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
            "INSERT INTO erased_event_keys (user_id, device_id, key_hash) VALUES (%s, %s, %s)",
            (owner.user, owner.device, b"key"),
        )
        admin.execute(
            "INSERT INTO export_jobs (user_id, id, requested_at) VALUES (%s, %s, now())",
            (owner.user, owner.export),
        )
        admin.execute(
            "INSERT INTO export_chunks (user_id, export_id, number, content)"
            " VALUES (%s, %s, 0, %s)",
            (owner.user, owner.export, b"file"),
        )
        admin.execute(
            "INSERT INTO erase_requests (user_id, request_id, requested_at, finished_at)"
            " VALUES (%s, gen_random_uuid(), now(), now())",
            (owner.user,),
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
