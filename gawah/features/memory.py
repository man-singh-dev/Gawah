"""Builds memories from events. The worker runs this, and a question will run it first too."""

from collections import defaultdict
from datetime import date
from uuid import UUID, uuid5

from gawah import db, fence
from gawah.rules.memory import can_repeat, repeat_days
from gawah.rules.text import split_sentences

MOST_AT_ONCE = 500

# The sentences that prove a memory: event row number -> place of the sentence in it.
type Sources = dict[int, int]


def memory_id(owner_id: UUID, kind: str, source: str) -> UUID:
    """Always the same for the same source, so building again never changes an ID."""
    return uuid5(owner_id, f"{kind}:{source}")


class RebuiltMemories:
    """Works out memories from the events it is given, by the same rules as the live ones."""

    def __init__(self, owner_id: UUID) -> None:
        self._owner_id = owner_id
        self._records: list[dict[str, object]] = []
        # For each sentence, every event it was said in: public ID, day and exact words.
        self._said: defaultdict[bytes, dict[UUID, tuple[date, str]]] = defaultdict(dict)

    def _record(self, kind: str, source: str, proof: list[tuple[UUID, str]]) -> dict[str, object]:
        return {
            "memoryId": str(memory_id(self._owner_id, kind, source)),
            "kind": kind,
            "sources": [{"eventId": str(event_id), "quote": quote} for event_id, quote in proof],
        }

    def add(self, event_id: UUID, day: date, text: str) -> None:
        for place, sentence in enumerate(split_sentences(text)):
            if sentence.kind is not None:
                proof = [(event_id, sentence.quote)]
                self._records.append(self._record(sentence.kind, f"{event_id}:{place}", proof))
            if can_repeat(sentence.normalised):
                # Said twice in one event, the first place counts, as in the live memories.
                self._said[sentence.normalised_hash].setdefault(event_id, (day, sentence.quote))

    def records(self) -> list[dict[str, object]]:
        repeats = []
        for sentence, events in self._said.items():
            days = repeat_days(day for day, _ in events.values())
            proof = [(event_id, quote) for event_id, (day, quote) in events.items() if day in days]
            if proof:
                repeats.append(self._record("REPEAT", sentence.hex(), proof))
        return self._records + repeats


async def _add_sources(conn: db.Connection, owner_id: UUID, wanted: dict[UUID, Sources]) -> None:
    rows = sorted(
        (memory, event_pk, place)
        for memory, sources in wanted.items()
        for event_pk, place in sources.items()
    )
    await conn.execute(
        "INSERT INTO memory_sources (user_id, memory_id, event_pk, place)"
        " SELECT %s::uuid, new.* FROM unnest(%s::uuid[], %s::bigint[], %s::int[]) AS new"
        " ON CONFLICT DO NOTHING",
        (owner_id, [row[0] for row in rows], [row[1] for row in rows], [row[2] for row in rows]),
    )


async def _add_memories(conn: db.Connection, owner_id: UUID, kinds: dict[UUID, str]) -> None:
    rows = sorted(kinds.items())
    await conn.execute(
        "INSERT INTO memories (user_id, id, kind)"
        " SELECT %s::uuid, new.* FROM unnest(%s::uuid[], %s::text[]) AS new"
        " ON CONFLICT DO NOTHING",
        (owner_id, [row[0] for row in rows], [row[1] for row in rows]),
    )


async def _wanted_repeats(
    conn: db.Connection, owner_id: UUID, hashes: list[bytes]
) -> dict[UUID, Sources]:
    """What each repeat should cite now. Empty sources mean it is not a repeat."""
    rows = await conn.execute(
        "SELECT normalised_hash, event_pk, local_date, min(place) FROM event_phrases"
        " JOIN events ON events.user_id = event_phrases.user_id AND events.id = event_pk"
        " WHERE normalised_hash = ANY(%s) GROUP BY normalised_hash, event_pk, local_date",
        (hashes,),
    )
    said: defaultdict[bytes, list[tuple[int, date, int]]] = defaultdict(list)
    for sentence, event_pk, day, place in await rows.fetchall():
        said[sentence].append((event_pk, day, place))
    wanted: dict[UUID, Sources] = {}
    for sentence in hashes:
        times = said[sentence]
        proof = repeat_days(day for _, day, _ in times)
        wanted[memory_id(owner_id, "REPEAT", sentence.hex())] = {
            event_pk: place for event_pk, day, place in times if day in proof
        }
    return wanted


async def update_repeats(conn: db.Connection, owner_id: UUID, hashes: list[bytes]) -> None:
    """Brings the repeats for these sentences up to date. Needs the derive lock, or the owner lock alone.

    Only the sources that differ are touched. Deleting a source also deletes the citations
    that point to it, so deleting everything and starting again would damage old answers.
    """
    wanted = await _wanted_repeats(conn, owner_id, hashes)
    repeats = {memory: "REPEAT" for memory, sources in wanted.items() if sources}
    await _add_memories(conn, owner_id, repeats)
    await _add_sources(conn, owner_id, wanted)
    rows = await conn.execute(
        "SELECT memory_id, event_pk FROM memory_sources WHERE memory_id = ANY(%s)", (list(wanted),)
    )
    for memory, event_pk in await rows.fetchall():
        if event_pk not in wanted[memory]:
            await conn.execute(
                "DELETE FROM memory_sources WHERE memory_id = %s AND event_pk = %s",
                (memory, event_pk),
            )
    await conn.execute(
        "DELETE FROM memories WHERE id = ANY(%s)", ([m for m in wanted if m not in repeats],)
    )


async def derive_waiting(pool: db.Pool, owner_id: UUID, erase_epoch: int) -> bool:
    """Handles this owner's waiting events, up to 500. Returns True if more are waiting."""
    async with db.owner_transaction(pool, owner_id, erase_epoch) as conn:
        await fence.lock_derive(conn, owner_id)
        rows = await conn.execute(
            "SELECT id, public_id, payload FROM derive_tasks"
            " JOIN events ON events.user_id = derive_tasks.user_id AND events.id = event_pk"
            " ORDER BY id LIMIT %s",
            (MOST_AT_ONCE,),
        )
        events = await rows.fetchall()
        kinds: dict[UUID, str] = {}
        wanted: dict[UUID, Sources] = {}
        hashes: set[bytes] = set()
        for event_pk, public_id, text in events:
            for place, sentence in enumerate(split_sentences(text)):
                if sentence.kind is not None:
                    memory = memory_id(owner_id, sentence.kind, f"{public_id}:{place}")
                    kinds[memory] = sentence.kind
                    wanted[memory] = {event_pk: place}
                if can_repeat(sentence.normalised):
                    hashes.add(sentence.normalised_hash)
        await _add_memories(conn, owner_id, kinds)
        await _add_sources(conn, owner_id, wanted)
        await update_repeats(conn, owner_id, sorted(hashes))
        # In the same transaction. After a crash the tasks are still here and run again.
        await conn.execute(
            "DELETE FROM derive_tasks WHERE event_pk = ANY(%s)", ([event[0] for event in events],)
        )
        left = await (await conn.execute("SELECT EXISTS (SELECT 1 FROM derive_tasks)")).fetchone()
    return left == (True,)
