"""Erase, export and the locks that order them against uploads."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from gawah import db, worker
from gawah.features import account, capture, device, erase
from tests.conftest import (
    PASSWORD,
    SyncConnection,
    find_word,
    make_event,
    new_email,
    register_device,
    running_app,
    sign_up,
    someone_is_waiting,
)


def pause_uploads(monkeypatch: pytest.MonkeyPatch) -> tuple[asyncio.Event, asyncio.Event]:
    """Uploads stop with everything written. Only the last check and the commit are left."""
    paused, may_continue = asyncio.Event(), asyncio.Event()
    real_check = capture.final_check

    async def wait_then_check(conn: db.Connection, erase_epoch: int) -> None:
        paused.set()
        await may_continue.wait()
        await real_check(conn, erase_epoch)

    monkeypatch.setattr(capture, "final_check", wait_then_check)
    return paused, may_continue


@pytest.mark.parametrize("request_in_progress", ["upload", "registration"])
async def test_erase_beats_in_flight_upload(
    app_connection_string: str,
    admin: SyncConnection,
    pool: db.Pool,
    monkeypatch: pytest.MonkeyPatch,
    request_in_progress: str,
) -> None:
    async with asyncio.timeout(20), running_app(app_connection_string) as client:
        owner = await sign_up(client, new_email())
        wearable = await register_device(client, owner)
        await wearable.switch("on", 0)
        erase_body = {"requestId": str(uuid4()), "password": PASSWORD}

        if request_in_progress == "upload":
            paused, may_continue = pause_uploads(monkeypatch)
            running = asyncio.create_task(wearable.upload(make_event("e-1", text="A wombat.")))
            await paused.wait()
            erasing = asyncio.create_task(
                client.post("/v1/erasures", json=erase_body, headers=owner)
            )
            while not erasing.done() and not await someone_is_waiting(pool):
                pass
            assert not erasing.done(), "the erase did not wait for the running upload"
            may_continue.set()
            erased = await erasing
        else:
            # Signed in before the erase, but it only reaches the database afterwards.
            paused, may_continue = asyncio.Event(), asyncio.Event()
            real_register = device.register

            async def wait_then_register(
                pool: db.Pool, signed_in: account.SignedInOwner, now: datetime
            ) -> UUID:
                paused.set()
                await may_continue.wait()
                return await real_register(pool, signed_in, now)

            monkeypatch.setattr(device, "register", wait_then_register)
            running = asyncio.create_task(client.post("/v1/devices", headers=owner))
            await paused.wait()
            erased = await client.post("/v1/erasures", json=erase_body, headers=owner)
            may_continue.set()

        reply = await running
        assert (reply.status_code, reply.json()["code"]) == (409, "ERASE_IN_PROGRESS")
        assert erased.json()["status"] == "DONE"
        assert (await client.get("/v1/devices", headers=owner)).json() == {"devices": []}
    assert find_word(admin, "wombat") == []


async def test_erase_survives_crash(
    app_connection_string: str,
    admin: SyncConnection,
    pool: db.Pool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def crash(*_: object) -> None:
        raise RuntimeError("the app died here")

    async with running_app(app_connection_string) as client:
        email = new_email()
        owner = await sign_up(client, email)
        wearable = await register_device(client, owner)
        await wearable.switch("on", 0)
        await wearable.upload(make_event("e-1", text="I decided to feed the axolotl."))
        erase_body = {"requestId": str(uuid4()), "password": PASSWORD}
        status_path = f"/v1/erasures/{erase_body['requestId']}"
        with monkeypatch.context() as patch:
            patch.setattr(erase, "finish_erase", crash)
            died = await client.post("/v1/erasures", json=erase_body, headers=owner)
        assert died.status_code == 500
        assert (await client.get(status_path, headers=owner)).json()["status"] == "PENDING"

        # Half done: the words are still there, but nobody can use or add any.
        assert find_word(admin, "axolotl") != []
        blocked = await client.get("/v1/events", headers=owner)
        assert (blocked.status_code, blocked.json()["code"]) == (409, "ERASE_IN_PROGRESS")
        refused = await wearable.upload(make_event("e-2"))
        assert (refused.status_code, refused.json()["code"]) == (409, "ERASE_IN_PROGRESS")
        login = await client.post("/v1/login", json={"email": email, "password": PASSWORD})
        assert login.status_code == 200

        audit_key = db.read_secret("audit_key")
        assert not await worker.finish_late_erase(pool, audit_key, datetime.now(UTC))
        in_a_minute = datetime.now(UTC) + timedelta(minutes=1)
        assert await worker.finish_late_erase(pool, audit_key, in_a_minute)
        assert not await worker.finish_late_erase(pool, audit_key, in_a_minute)

        done = (await client.get(status_path, headers=owner)).json()
        assert (done["status"], done["receipt"]["events"]) == ("DONE", 1)
        assert (await wearable.upload(make_event("e-2"))).status_code == 401
        assert find_word(admin, "axolotl") == []
        receipts = (await client.get("/v1/audit", headers=owner)).json()["receipts"]
        assert receipts == [done["receipt"]]


def test_export_sequence_has_cache_one(admin: SyncConnection) -> None:
    """With a larger cache, numbers could be handed out of order and the cutoff would be wrong."""
    row = admin.execute("SELECT seqcache FROM pg_sequence WHERE seqrelid = 'record_no'::regclass")
    assert row.fetchone() == (1,)


async def test_export_cutoff(
    app_connection_string: str,
    admin: SyncConnection,
    pool: db.Pool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with asyncio.timeout(20), running_app(app_connection_string) as client:
        owner = await sign_up(client, new_email())
        wearable = await register_device(client, owner)
        await wearable.switch("on", 0)

        def events_in(export: dict[str, str]) -> list[str]:
            rows = admin.execute(
                "SELECT event_id FROM events JOIN export_jobs USING (user_id)"
                " WHERE export_jobs.id = %s AND events.record_no < cutoff",
                (export["exportId"],),
            )
            return [event_id for (event_id,) in rows]

        paused, may_continue = pause_uploads(monkeypatch)
        uploading = asyncio.create_task(wearable.upload(make_event("before")))
        await paused.wait()
        starting = asyncio.create_task(client.post("/v1/exports", headers=owner))
        while not starting.done() and not await someone_is_waiting(pool):
            pass
        assert not starting.done(), "the export did not wait for the running upload"
        may_continue.set()
        await uploading
        export = (await starting).json()
        assert events_in(export) == ["before"]
        await wearable.upload(make_event("after"))
        assert events_in(export) == ["before"]

        # Asking again while it is active gives the same export.
        assert (await client.post("/v1/exports", headers=owner)).json() == export


async def test_erased_event_stops_citation(
    app_connection_string: str, admin: SyncConnection
) -> None:
    async with running_app(app_connection_string) as client:
        owner = await sign_up(client, new_email())
        wearable = await register_device(client, owner)
        await wearable.switch("on", 0)
        said = {day: "Drink more water." for day in (1, 15, 16, 30)}
        said[20] = "I decided to buy the zebrafish."
        await wearable.upload(
            *(
                make_event(f"day-{day}", capturedAt=f"2025-12-{day:02}T10:00:00Z", text=text)
                for day, text in said.items()
            )
        )
        events = (await client.get("/v1/events", headers=owner)).json()["events"]
        event_on = {event["capturedAt"][8:10]: event["eventId"] for event in events}

        async def ask(text: str) -> dict[str, object]:
            body = {"text": text, "askedAt": "2026-01-02T18:15:00+05:30"}
            reply: dict[str, object] = (
                await client.post("/v1/questions", json=body, headers=owner)
            ).json()
            return reply

        async def what_is_left(answer: dict[str, object]) -> tuple[object, int]:
            path = f"/v1/questions/{answer['questionId']}"
            reopened = (await client.get(path, headers=owner)).json()
            return reopened["status"], len(reopened["citations"])

        async def erase_day(day: str) -> None:
            reply = await client.delete(f"/v1/events/{event_on[day]}", headers=owner)
            assert reply.status_code == 204

        decision, habit = await ask("What did I decide?"), await ask("What do I keep saying?")
        assert await what_is_left(decision) == ("ANSWERED", 1)
        assert await what_is_left(habit) == ("ANSWERED", 4)
        # Four days drop to three: still a habit, with one witness fewer.
        await erase_day("16")
        assert await what_is_left(habit) == ("ANSWERED", 3)
        # Three drop to two: no habit any more, although two events are left.
        await erase_day("15")
        assert await what_is_left(habit) == ("EVIDENCE_ERASED", 0)
        assert (await ask("What do I keep saying?"))["status"] == "NO_SUPPORT"

        assert "events" in find_word(admin, "zebrafish")
        await erase_day("20")
        assert await what_is_left(decision) == ("EVIDENCE_ERASED", 0)
        assert (await ask("What did I decide?"))["status"] == "NO_SUPPORT"
        assert find_word(admin, "zebrafish") == []

        receipts = (await client.get("/v1/audit", headers=owner)).json()["receipts"]
    assert [(each["events"], each["memories"]) for each in receipts] == [(1, 1), (1, 1), (1, 0)]


async def test_audit_is_content_free(app_connection_string: str, admin: SyncConnection) -> None:
    async with running_app(app_connection_string) as client:
        owner = await sign_up(client, new_email())
        wearable = await register_device(client, owner)
        await wearable.switch("on", 0)
        await wearable.upload(make_event("e-quokka", text="I decided to visit the quokka."))
        question = {"text": "What about the quokka?", "askedAt": "2026-06-02T10:00:00+05:30"}
        asked = await client.post("/v1/questions", json=question, headers=owner)
        assert asked.json()["status"] == "ANSWERED"
        assert len(find_word(admin, "quokka")) >= 3
        export = (await client.post("/v1/exports", headers=owner)).json()

        request = {"requestId": str(uuid4()), "password": "wrong password"}
        refused = await client.post("/v1/erasures", json=request, headers=owner)
        assert (refused.status_code, refused.json()["code"]) == (403, "WRONG_PASSWORD")
        reply = await client.post(
            "/v1/erasures", json=request | {"password": PASSWORD}, headers=owner
        )
        receipt = reply.json()["receipt"]
        assert {name: receipt[name] for name in ("events", "memories", "devices", "answers")} == {
            "events": 1,
            "memories": 1,
            "devices": 1,
            "answers": 1,
        }
        assert find_word(admin, "quokka") == []
        gone = await client.get(f"/v1/exports/{export['exportId']}", headers=owner)
        assert gone.status_code == 404
        # The old device is gone, and the account still works.
        assert (await wearable.upload(make_event("e-2"))).status_code == 401
        assert (await client.get("/v1/devices", headers=owner)).json() == {"devices": []}
