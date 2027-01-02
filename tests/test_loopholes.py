"""One test for each of loopholes 1 to 6 in README.md."""

import asyncio
import json
import random
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from psycopg import sql

from gawah import db
from gawah.features import audit
from tests.conftest import (
    OWNER_TABLES,
    PASSWORD,
    Owner,
    SyncConnection,
    act_as,
    make_event,
    new_email,
    register_device,
    running_app,
    sign_up,
)


@pytest.mark.parametrize("table", OWNER_TABLES)
def test_rls_blocks_unfiltered_query(
    app_conn: SyncConnection, asha: Owner, bilal: Owner, table: str
) -> None:
    """Loophole 1: forgetting the user filter must not show someone else's rows."""
    # The mistake we are testing: no "WHERE user_id = ...".
    query_without_filter = sql.SQL("SELECT user_id FROM {}").format(sql.Identifier(table))

    with app_conn.transaction():
        act_as(app_conn, bilal)
        owners_seen = [row[0] for row in app_conn.execute(query_without_filter)]
    asha_rows = owners_seen.count(asha.user)
    assert asha_rows == 0, f"Bilal's query on {table} returned {asha_rows} of Asha's rows"
    # Bilal must still see their own row, or an empty table would pass too.
    assert owners_seen == [bilal.user]

    # The user setting ended with the transaction, so the connection is nobody again.
    assert app_conn.execute(query_without_filter).fetchall() == []


async def test_log_canary(app_connection_string: str, admin: SyncConnection) -> None:
    """Loophole 4: an error reply must not repeat what the user typed."""
    async with running_app(app_connection_string) as client:
        # The email is missing, so the sign-up is refused.
        reply = await client.post("/v1/signup", json={"password": "CANARY-password"})
    assert reply.status_code == 422
    assert "CANARY" not in reply.text, f"the reply repeated the password: {reply.text}"
    # The reply must still say what to fix.
    assert reply.json()["code"] == "INVALID_REQUEST"
    assert "email" in reply.json()["message"]

    async with running_app(app_connection_string) as client:
        device = await register_device(client, await sign_up(client, new_email()))
        await device.switch("on", 0)
        # The text is an object and not a string, and the event ID is private text.
        reply = await device.upload(make_event("e-1", text={"x": "CANARY words"}))
        bad_id = await device.upload(make_event("CANARY words"))
    assert (reply.status_code, reply.json()["code"]) == (422, "INVALID_REQUEST")
    assert "CANARY" not in reply.text, f"the reply repeated the event: {reply.text}"
    assert "text" in reply.json()["message"]
    assert bad_id.json()["results"] == [
        {"eventId": None, "status": "rejected", "code": "INVALID_EVENT_ID"}
    ]

    # PostgreSQL's own log repeats private text too, unless these are set.
    for name, safe_value in {
        "log_error_verbosity": "terse",
        "log_min_error_statement": "panic",
        "log_parameter_max_length_on_error": "0",
    }.items():
        assert admin.execute("SELECT current_setting(%s)", (name,)).fetchone() == (safe_value,)


async def test_hostile_input(app_connection_string: str, admin: SyncConnection) -> None:
    """Loophole 3, and other unusual input that we accept or refuse."""
    now = datetime.now(UTC)
    sql_text = "'); DROP TABLE events; -- %s {x} <script>"
    cases: list[tuple[dict[str, object], str]] = [
        ({"text": ""}, "EMPTY_PAYLOAD"),
        ({"text": " \n\t "}, "EMPTY_PAYLOAD"),
        ({"text": "a" * 8192}, "stored"),
        ({"text": "a" * 8193}, "PAYLOAD_TOO_LARGE"),
        # 2,731 characters, but 8,193 bytes.
        ({"text": "\u6c34" * 2731}, "PAYLOAD_TOO_LARGE"),
        ({"text": "nul \0"}, "INVALID_TEXT"),
        ({"text": "half a letter \ud83d"}, "INVALID_TEXT"),
        ({"text": "\ufdfa" * 2000}, "stored"),
        ({"text": "\u202ehidden\u200b"}, "stored"),
        ({"text": sql_text}, "stored"),
        ({"eventId": "x" * 129}, "INVALID_EVENT_ID"),
        ({"eventId": "a' OR 1=1"}, "INVALID_EVENT_ID"),
        ({"sequence": -1}, "INVALID_SEQUENCE"),
        ({"sequence": 2**53 - 1}, "stored"),
        ({"sequence": 2**53}, "INVALID_SEQUENCE"),
        ({"sequence": 10**30}, "INVALID_SEQUENCE"),
        ({"capturedAt": "2026-02-30T10:00:00+05:30"}, "INVALID_TIME"),
        ({"capturedAt": "2026-02-20T10:00:60+05:30"}, "INVALID_TIME"),
        ({"capturedAt": "2026-02-20T10:00:00"}, "INVALID_TIME"),
        ({"capturedAt": "2026-02-20T10:00:00+19:00"}, "INVALID_TIME"),
        ({"capturedAt": "2026-02-20"}, "INVALID_TIME"),
        ({"capturedAt": "1767000000"}, "INVALID_TIME"),
        ({"capturedAt": "1999-12-31T10:00:00+05:30"}, "TIME_OUT_OF_RANGE"),
        ({"capturedAt": "0001-01-01T00:00:00+14:00"}, "TIME_OUT_OF_RANGE"),
        ({"capturedAt": "9999-12-31T23:59:59-12:00"}, "TIME_OUT_OF_RANGE"),
        ({"capturedAt": (now + timedelta(minutes=4)).isoformat()}, "stored"),
        ({"capturedAt": (now + timedelta(minutes=7)).isoformat()}, "TIME_OUT_OF_RANGE"),
        ({"text": "same ID twice", "eventId": "twice"}, "stored"),
        ({"text": "same ID twice", "eventId": "twice"}, "duplicate"),
        ({"text": "but other words", "eventId": "twice"}, "conflict"),
    ]
    event = json.dumps(make_event("e-1"))
    bodies: list[tuple[str, int]] = [
        ('{"events":[], "events":[' + event + "]}", 400),
        ("[" * 200_000, 400),
        ('{"events": NaN}', 400),
        ("", 400),
        ("[]", 422),
        ('{"events":[]}', 422),
        ('{"userId":"x","events":[' + event + "]}", 422),
        ('{"events":[' + event.replace('"sequence": 1', '"sequence": "1"') + "]}", 422),
        ('{"events":[' + ",".join([event] * 201) + "]}", 413),
        (" " * (2 * 1024 * 1024 + 1), 413),
    ]
    path = "/v1/events:batch"
    async with running_app(app_connection_string) as client:
        device = await register_device(client, await sign_up(client, new_email()))
        await device.switch("on", 0)
        events = [make_event(f"e-{place}") | change for place, (change, _) in enumerate(cases)]
        reply = await device.upload(*events)
        assert reply.status_code == 200
        outcomes = [
            result.get("code", result["status"]) for result in reply.json()["results"]
        ]
        assert outcomes == [expected for _, expected in cases]

        # 8,100 bytes, so under the limit. Random, because PostgreSQL can shrink repeated letters.
        chinese = "".join(chr(random.randint(0x4E00, 0x9FFF)) for _ in range(2700))
        reply = await device.upload(make_event("chinese", text=chinese))
        assert reply.status_code == 200, f"valid text was refused: {reply.text}"

        for body, expected_status in bodies:
            content = body.encode()
            reply = await client.post(path, content=content, headers=device.sign("POST", path, content))
            assert reply.status_code == expected_status, (body[:60], reply.text)
        headers = device.sign("POST", path, b"x") | {"Content-Encoding": "gzip"}
        assert (await client.post(path, content=b"x", headers=headers)).status_code == 415
    # Stored exactly as sent.
    found = admin.execute(
        "SELECT count(*) FROM events WHERE device_id = %s AND payload = %s", (device.id, sql_text)
    ).fetchone()
    assert found == (1,)


async def test_same_erase_twice(app_connection_string: str) -> None:
    """Loophole 6: one erase request, sent 8 times at once, must run once."""
    async with running_app(app_connection_string) as client:
        owner = await sign_up(client, new_email())
        device = await register_device(client, owner)
        await device.switch("on", 0)
        await device.upload(make_event("e-1"))
        request = {"requestId": str(uuid4()), "password": PASSWORD}
        replies = await asyncio.gather(
            *(client.post("/v1/erasures", json=request, headers=owner) for _ in range(8))
        )
        assert [reply.status_code for reply in replies] == [200] * 8
        receipts = (await client.get("/v1/audit", headers=owner)).json()["receipts"]
        assert len(receipts) == 1, f"one request wrote {len(receipts)} audit entries"
        # Everyone who asked gets the same receipt, now and later.
        later = await client.post("/v1/erasures", json=request, headers=owner)
        for reply in (*replies, later):
            assert reply.json() == {
                "requestId": request["requestId"],
                "status": "DONE",
                "receipt": receipts[0],
            }


async def test_old_buffer_after_erase(app_connection_string: str) -> None:
    """Loophole 2: erased words must not come back through a newly registered device."""
    old_words = make_event("e-1", text="I decided to take the Pune job.")
    async with running_app(app_connection_string) as client:
        owner = await sign_up(client, new_email())
        first = await register_device(client, owner)
        await first.switch("on", 0)
        assert (await first.upload(old_words)).json()["results"][0]["status"] == "stored"
        request = {"requestId": str(uuid4()), "password": PASSWORD}
        erased = await client.post("/v1/erasures", json=request, headers=owner)
        assert erased.json()["status"] == "DONE"

        # The wearable still has its old buffer, and is registered again.
        second = await register_device(client, owner)
        await second.switch("on", 0)
        reply = await second.upload(old_words)
        result = reply.json()["results"][0]
        assert result.get("code") == "CAPTURED_BEFORE_ERASE", f"erased words came back: {result}"
        timeline = await client.get("/v1/events", headers=owner)
        assert timeline.json()["events"] == []
        # Words spoken after the erase are welcome.
        new_words = make_event("e-2", capturedAt=datetime.now(UTC).isoformat())
        assert (await second.upload(new_words)).json()["results"][0]["status"] == "stored"


async def test_audit_tamper(app_connection_string: str, admin: SyncConnection) -> None:
    """Loophole 5: a superuser cannot change or remove an audit entry unnoticed."""
    # Other tests add rows that are not real entries.
    admin.execute("TRUNCATE erase_audit")
    audit.CODES_FILE.unlink(missing_ok=True)
    async with running_app(app_connection_string) as client:
        owner = await sign_up(client, new_email())
        device = await register_device(client, owner)
        await device.switch("on", 0)
        await device.upload(*(make_event(f"e-{number}") for number in range(4)))
        events = (await client.get("/v1/events", headers=owner)).json()["events"]
        for event in events[:3]:
            erased = await client.delete(f"/v1/events/{event['eventId']}", headers=owner)
            assert erased.status_code == 204
        audit_key = db.read_secret("audit_key")
        assert audit.find_tampering(admin, audit_key) is None
        found = {}
        for tampering in (
            "UPDATE erase_audit SET events = 0 WHERE seq = 2",
            "DELETE FROM erase_audit WHERE seq = 2",
            "DELETE FROM erase_audit WHERE seq = 3",
        ):
            # Each one starts from the untouched chain.
            with admin.transaction(force_rollback=True):
                admin.execute(tampering)
                found[tampering] = audit.find_tampering(admin, audit_key)
        for tampering, problem in found.items():
            assert problem is not None, f"not noticed: {tampering}"

        # The next erase takes the number of the deleted entry, and the chain fits again.
        admin.execute("DELETE FROM erase_audit WHERE seq = 3")
        await client.delete(f"/v1/events/{events[3]['eventId']}", headers=owner)
        assert admin.execute("SELECT max(seq) FROM erase_audit").fetchone() == (3,)
        assert audit.find_tampering(admin, audit_key) is not None
