"""Database connections and the migration runner."""

import hashlib
import os
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import TupleRow
from psycopg_pool import AsyncConnectionPool

MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"

type Connection = psycopg.AsyncConnection[TupleRow]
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
    # We rely on this level (DESIGN.md section 3), so do not leave it to the server default.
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
