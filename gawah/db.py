"""Connections and the migration runner."""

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


def conninfo(role: str, password: str, database: str = "gawah") -> str:
    return make_conninfo(
        host=os.environ.get("GAWAH_DB_HOST", "db"),
        dbname=database,
        user=role,
        password=password,
        connect_timeout=5,
    )


async def _configure(conn: Connection) -> None:
    # Named here so that a server setting cannot change it. See DESIGN.md section 3.
    await conn.set_isolation_level(psycopg.IsolationLevel.READ_COMMITTED)


def create_pool(info: str) -> Pool:
    """Build a closed pool. Autocommit means only conn.transaction() opens a transaction."""
    return AsyncConnectionPool(
        info,
        connection_class=psycopg.AsyncConnection[TupleRow],
        kwargs={"autocommit": True},
        min_size=1,
        max_size=10,
        timeout=5,
        open=False,
        configure=_configure,
        # Replaces connections that died when the database restarted.
        check=AsyncConnectionPool.check_connection,
    )


def ensure_app_role(conn: psycopg.Connection[TupleRow], password: str) -> None:
    """Create the app role, or set its password again if it already exists."""
    exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'app'").fetchone()
    # CREATE ROLE cannot take parameters, so Literal quotes the password safely.
    statement = sql.SQL(
        "{} ROLE app LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
    ).format(sql.SQL("ALTER" if exists else "CREATE"), sql.Literal(password))
    try:
        conn.execute(statement)
    except psycopg.Error as error:
        # "from None" hides the original error, which could repeat the statement.
        raise RuntimeError(f"could not set up the app role ({error.sqlstate})") from None


def run_migrations(conn: psycopg.Connection[TupleRow], folder: Path = MIGRATIONS) -> list[str]:
    """Apply new files in number order, each in its own transaction. Returns the new names."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " name text PRIMARY KEY, sha256 bytea NOT NULL,"
        " applied_at timestamptz NOT NULL DEFAULT now())"
    )
    done: dict[str, bytes] = {
        row[0]: row[1] for row in conn.execute("SELECT name, sha256 FROM schema_migrations")
    }
    applied: list[str] = []
    for path in sorted(folder.glob("[0-9]*.sql")):
        # Same bytes on every system, whatever line endings Git used when checking out.
        content = path.read_bytes().replace(b"\r\n", b"\n")
        digest = hashlib.sha256(content).digest()
        if path.name in done:
            if done[path.name] != digest:
                raise RuntimeError(f"{path.name} was changed after it was applied")
            continue
        with conn.transaction():
            # Bytes, because this is our own trusted file and not a query built from input.
            conn.execute(content)
            conn.execute(
                "INSERT INTO schema_migrations (name, sha256) VALUES (%s, %s)",
                (path.name, digest),
            )
        applied.append(path.name)
    return applied


def migrate(database: str = "gawah") -> list[str]:
    """Create the app role, then apply the migrations. Connects as postgres."""
    info = conninfo("postgres", read_secret("postgres_password"), database)
    with psycopg.connect(info, autocommit=True) as conn:
        ensure_app_role(conn, read_secret("app_password"))
        return run_migrations(conn)
