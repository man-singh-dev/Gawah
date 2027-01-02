"""Database connections, the owner transaction and the migration runner."""

import hashlib
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import TupleRow
from psycopg_pool import AsyncConnectionPool

from gawah import fence
from gawah.errors import ApiError

MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"

type Connection = fence.Connection
type Pool = AsyncConnectionPool[psycopg.AsyncConnection[TupleRow]]


def secrets_folder() -> Path:
    return Path(os.environ.get("GAWAH_SECRETS", "/run/gawah"))


def read_secret(name: str) -> str:
    return (secrets_folder() / name).read_text(encoding="ascii")


def connection_string(role: str, password: str, database: str = "gawah") -> str:
    return make_conninfo(
        host=os.environ.get("GAWAH_DB_HOST", "db"),
        dbname=database,
        user=role,
        password=password,
        connect_timeout=5,
    )


async def _use_read_committed(conn: Connection) -> None:
    # After waiting for a lock, the next read must see fresh data. Only this level does that,
    # so do not leave it to the server default.
    await conn.set_isolation_level(psycopg.IsolationLevel.READ_COMMITTED)


def create_pool(connection_details: str) -> Pool:
    """Make the pool without opening it. Only conn.transaction() starts a transaction."""
    return AsyncConnectionPool(
        connection_details,
        connection_class=psycopg.AsyncConnection[TupleRow],
        kwargs={"autocommit": True},
        min_size=1,
        max_size=10,
        timeout=5,
        open=False,
        configure=_use_read_committed,
        # Swaps out connections that died in a database restart.
        check=AsyncConnectionPool.check_connection,
    )


class EraseStarted(ApiError):
    """The owner started an erase after this request was signed in."""

    def __init__(self) -> None:
        super().__init__(
            409, "ERASE_IN_PROGRESS", "Your data is being erased. Try again soon.", retryable=True
        )


async def check_erase_epoch(conn: Connection, expected: int) -> None:
    cursor = await conn.execute("SELECT erase_epoch FROM owner_state")
    if await cursor.fetchone() != (expected,):
        raise EraseStarted


@asynccontextmanager
async def _locked_transaction(
    pool: Pool, owner_id: UUID, *, alone: bool, wait_seconds: float
) -> AsyncIterator[Connection]:
    async with pool.connection() as conn, conn.transaction():
        await conn.execute("SELECT set_config('app.user_id', %s, true)", (str(owner_id),))
        await conn.execute(
            "SELECT set_config('lock_timeout', %s, true)", (f"{round(wait_seconds * 1000)}ms",)
        )
        # The lock must be its own statement. The read after it then sees what
        # the previous holder committed while we were waiting.
        await fence.lock_owner(conn, owner_id, alone=alone)
        yield conn


async def refuse_while_erasing(conn: Connection) -> None:
    unfinished = await conn.execute("SELECT 1 FROM erase_requests WHERE finished_at IS NULL")
    if await unfinished.fetchone() is not None:
        raise EraseStarted


@asynccontextmanager
async def owner_transaction(
    pool: Pool,
    owner_id: UUID,
    erase_epoch: int,
    *,
    alone: bool = False,
    wait_seconds: float = 5,
    while_erasing: bool = False,
) -> AsyncIterator[Connection]:
    """Every read or write of an owner's data happens inside one of these.

    erase_epoch is the value seen when the request was signed in.
    alone=True keeps out everyone else working on this owner, as an erase needs.
    while_erasing=True is for login and logout, which must work during an unfinished erase.
    """
    async with _locked_transaction(
        pool, owner_id, alone=alone, wait_seconds=wait_seconds
    ) as conn:
        await check_erase_epoch(conn, erase_epoch)
        if not while_erasing:
            await refuse_while_erasing(conn)
        yield conn


@asynccontextmanager
async def erase_transaction(
    pool: Pool, owner_id: UUID, *, alone: bool, wait_seconds: float = 5
) -> AsyncIterator[Connection]:
    """Only for erasing everything. It is what changes the epoch, so it does not compare it.

    Otherwise a retry of the same erase would be refused because of its own first attempt.
    """
    async with _locked_transaction(
        pool, owner_id, alone=alone, wait_seconds=wait_seconds
    ) as conn:
        yield conn


@asynccontextmanager
async def new_owner_transaction(pool: Pool, owner_id: UUID) -> AsyncIterator[Connection]:
    """Only for sign-up. The owner does not exist yet, so there is no erase epoch to compare."""
    async with _locked_transaction(pool, owner_id, alone=False, wait_seconds=5) as conn:
        yield conn


async def retry_deadlocks[Result](work: Callable[[], Awaitable[Result]]) -> Result:
    """Our lock order should prevent deadlocks. If one still happens, nothing was saved, so try again."""
    for _ in range(2):
        try:
            return await work()
        except psycopg.errors.DeadlockDetected:
            pass
    return await work()


def ensure_app_role(conn: psycopg.Connection[TupleRow], password: str) -> None:
    """Create the app role, or reset its password if it is already there."""
    exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'app'").fetchone()
    # CREATE ROLE does not accept parameters, so let Literal do the quoting.
    statement = sql.SQL(
        "{} ROLE app LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
    ).format(sql.SQL("ALTER" if exists else "CREATE"), sql.Literal(password))
    try:
        conn.execute(statement)
    except psycopg.Error as error:
        # The original error could show the statement, password included. "from None" hides it.
        raise RuntimeError(f"could not set up the app role ({error.sqlstate})") from None


def run_migrations(conn: psycopg.Connection[TupleRow], folder: Path = MIGRATIONS) -> list[str]:
    """Run the new files in order, one transaction each, and return their names."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " name text PRIMARY KEY, sha256 bytea NOT NULL,"
        " applied_at timestamptz NOT NULL DEFAULT now())"
    )
    already_run: dict[str, bytes] = {
        row[0]: row[1] for row in conn.execute("SELECT name, sha256 FROM schema_migrations")
    }
    newly_run: list[str] = []
    for path in sorted(folder.glob("[0-9]*.sql")):
        # Windows checkouts can have different line endings. Keep the checksum the same everywhere.
        content = path.read_bytes().replace(b"\r\n", b"\n")
        checksum = hashlib.sha256(content).digest()
        if path.name in already_run:
            if already_run[path.name] != checksum:
                raise RuntimeError(f"{path.name} was changed after it was applied")
            continue
        with conn.transaction():
            # psycopg takes the raw file as bytes. It is our own file, not user input.
            conn.execute(content)
            conn.execute(
                "INSERT INTO schema_migrations (name, sha256) VALUES (%s, %s)",
                (path.name, checksum),
            )
        newly_run.append(path.name)
    return newly_run


def migrate(database: str = "gawah") -> list[str]:
    """Set up the app role and run the migrations, connected as postgres."""
    connection_details = connection_string("postgres", read_secret("postgres_password"), database)
    with psycopg.connect(connection_details, autocommit=True) as conn:
        ensure_app_role(conn, read_secret("app_password"))
        return run_migrations(conn)
