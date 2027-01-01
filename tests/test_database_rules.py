"""What the database itself refuses, whatever the Python code does."""

import psycopg
import pytest

from gawah import db
from tests.conftest import Owner, SyncConnection, act_as


def test_app_role_has_no_special_powers(app_conn: SyncConnection) -> None:
    role = app_conn.execute(
        "SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb"
        " FROM pg_roles WHERE rolname = current_user"
    ).fetchone()
    assert role == ("app", False, False, False, False)
    owned = app_conn.execute("SELECT count(*) FROM pg_tables WHERE tableowner = 'app'").fetchone()
    assert owned == (0,)


@pytest.mark.parametrize(
    "statement",
    ["SELECT id FROM users", "UPDATE users SET email = 'x@example.com'", "DELETE FROM users"],
)
def test_app_cannot_read_or_change_users(app_conn: SyncConnection, statement: str) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="permission denied"):
        app_conn.execute(statement.encode())


def test_sign_up_can_fill_only_its_own_columns(app_conn: SyncConnection) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="permission denied"):
        app_conn.execute(
            "INSERT INTO users (id, email, password_hash, created_at)"
            " VALUES (gen_random_uuid(), 'early@example.com', 'x', '2000-01-01')"
        )


@pytest.mark.parametrize(
    "statement", ["UPDATE erase_audit SET events = 0", "DELETE FROM erase_audit", "TRUNCATE erase_audit"]
)
def test_app_cannot_change_audit(app_conn: SyncConnection, statement: str) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="permission denied"):
        app_conn.execute(statement.encode())


def test_moving_the_only_source_is_refused(
    app_conn: SyncConnection, admin: SyncConnection, asha: Owner
) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="permission denied"):
        with app_conn.transaction():
            act_as(app_conn, asha)
            app_conn.execute(
                "UPDATE memory_sources SET memory_id = gen_random_uuid() WHERE memory_id = %s",
                (asha.memory,),
            )
    kept = admin.execute(
        "SELECT count(*) FROM memory_sources WHERE memory_id = %s", (asha.memory,)
    ).fetchone()
    assert kept == (1,)


def test_changing_event_text_is_refused(
    app_conn: SyncConnection, admin: SyncConnection, asha: Owner
) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="permission denied"):
        with app_conn.transaction():
            act_as(app_conn, asha)
            app_conn.execute("UPDATE events SET payload = 'I never said that.'")
    text = admin.execute("SELECT payload FROM events WHERE user_id = %s", (asha.user,)).fetchone()
    assert text == ("I decided to take the job.",)


@pytest.mark.parametrize("table", ["answer_citations", "entity_links"])
def test_other_evidence_cannot_be_updated(app_conn: SyncConnection, table: str) -> None:
    allowed = app_conn.execute("SELECT has_any_column_privilege(%s, 'UPDATE')", (table,)).fetchone()
    assert allowed == (False,)


def test_witness_required(app_conn: SyncConnection, asha: Owner) -> None:
    with pytest.raises(psycopg.errors.CheckViolation, match="no source event"):
        with app_conn.transaction():
            act_as(app_conn, asha)
            app_conn.execute(
                "INSERT INTO memories (user_id, id, kind)"
                " VALUES (%s, gen_random_uuid(), 'DECISION')",
                (asha.user,),
            )


def test_removing_the_last_witness_is_refused(app_conn: SyncConnection, asha: Owner) -> None:
    with pytest.raises(psycopg.errors.CheckViolation, match="no source event"):
        with app_conn.transaction():
            act_as(app_conn, asha)
            app_conn.execute("DELETE FROM memory_sources WHERE memory_id = %s", (asha.memory,))


def test_local_date_uses_the_event_offset(admin: SyncConnection, asha: Owner) -> None:
    """00:30 on Wednesday in India is still Tuesday in UTC. The owner's day is Wednesday."""
    row = admin.execute(
        "INSERT INTO events (user_id, captured_at, utc_offset_minutes, sequence, device_id,"
        " event_id, fingerprint, payload)"
        " VALUES (%s, '2026-12-30T00:30:00+05:30', 330, 2, %s, 'e-2', %s, 'x')"
        " RETURNING local_date::text, (captured_at AT TIME ZONE 'UTC')::date::text",
        (asha.user, asha.device, b"f"),
    ).fetchone()
    assert row == ("2026-12-30", "2026-12-29")


def test_postgres_log_settings(admin: SyncConnection) -> None:
    rows = admin.execute(
        "SELECT name, setting FROM pg_settings WHERE name IN ('log_error_verbosity',"
        " 'log_min_error_statement', 'log_parameter_max_length_on_error')"
    )
    assert {row[0]: row[1] for row in rows} == {
        "log_error_verbosity": "terse",
        "log_min_error_statement": "panic",
        "log_parameter_max_length_on_error": "0",
    }


def test_export_sequence_has_cache_one(admin: SyncConnection) -> None:
    row = admin.execute("SELECT seqcache FROM pg_sequence WHERE seqrelid = 'record_no'::regclass")
    assert row.fetchone() == (1,)


def test_migrations_run_once(database: str) -> None:
    assert db.migrate(database) == []
