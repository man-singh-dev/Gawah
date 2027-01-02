"""Erase, export and the locks that order them against uploads."""

import asyncio
from uuid import uuid4

import pytest

from gawah import db
from tests.conftest import (
    PASSWORD,
    Owner,
    SyncConnection,
    find_word,
    make_event,
    new_email,
    register_device,
    running_app,
    sign_up,
    someone_is_waiting,
)


async def test_upload_notices_an_erase_it_waited_for(pool: db.Pool, asha: Owner) -> None:
    async def upload() -> None:
        async with db.owner_transaction(pool, asha.user, erase_epoch=0):
            pass

    async with asyncio.timeout(10):
        async with db.owner_transaction(pool, asha.user, erase_epoch=0, alone=True) as erase:
            await erase.execute("UPDATE owner_state SET erase_epoch = erase_epoch + 1")
            upload_task = asyncio.create_task(upload())
            # Commit the erase only once the upload is stuck behind it, or already through.
            while not upload_task.done() and not await someone_is_waiting(pool):
                pass
        with pytest.raises(db.EraseStarted):
            await upload_task


def test_export_sequence_has_cache_one(admin: SyncConnection) -> None:
    """With a larger cache, numbers could be handed out of order and the cutoff would be wrong."""
    row = admin.execute("SELECT seqcache FROM pg_sequence WHERE seqrelid = 'record_no'::regclass")
    assert row.fetchone() == (1,)


async def test_erased_event_stops_citation(
    app_connection_string: str, admin: SyncConnection
) -> None:
    async with running_app(app_connection_string) as client:
        owner = await sign_up(client, new_email())
        device = await register_device(client, owner)
        await device.switch("on", 0)
        said = {day: "Drink more water." for day in (1, 15, 16, 30)}
        said[20] = "I decided to buy the zebrafish."
        await device.upload(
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

        async def erase(day: str) -> None:
            reply = await client.delete(f"/v1/events/{event_on[day]}", headers=owner)
            assert reply.status_code == 204

        decision, habit = await ask("What did I decide?"), await ask("What do I keep saying?")
        assert await what_is_left(decision) == ("ANSWERED", 1)
        assert await what_is_left(habit) == ("ANSWERED", 4)
        # Four days drop to three: still a habit, with one witness fewer.
        await erase("16")
        assert await what_is_left(habit) == ("ANSWERED", 3)
        # Three drop to two: no habit any more, although two events are left.
        await erase("15")
        assert await what_is_left(habit) == ("EVIDENCE_ERASED", 0)
        assert (await ask("What do I keep saying?"))["status"] == "NO_SUPPORT"

        assert "events" in find_word(admin, "zebrafish")
        await erase("20")
        assert await what_is_left(decision) == ("EVIDENCE_ERASED", 0)
        assert (await ask("What did I decide?"))["status"] == "NO_SUPPORT"
        assert find_word(admin, "zebrafish") == []

        receipts = (await client.get("/v1/audit", headers=owner)).json()["receipts"]
    assert [(each["events"], each["memories"]) for each in receipts] == [(1, 1), (1, 1), (1, 0)]


async def test_audit_is_content_free(app_connection_string: str, admin: SyncConnection) -> None:
    async with running_app(app_connection_string) as client:
        owner = await sign_up(client, new_email())
        device = await register_device(client, owner)
        await device.switch("on", 0)
        await device.upload(make_event("e-quokka", text="I decided to visit the quokka."))
        question = {"text": "What about the quokka?", "askedAt": "2026-06-02T10:00:00+05:30"}
        asked = await client.post("/v1/questions", json=question, headers=owner)
        assert asked.json()["status"] == "ANSWERED"
        assert len(find_word(admin, "quokka")) >= 3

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
        # The old device is gone, and the account still works.
        assert (await device.upload(make_event("e-2"))).status_code == 401
        assert (await client.get("/v1/devices", headers=owner)).json() == {"devices": []}
