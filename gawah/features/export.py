"""Exports: starting one, writing the file in the worker, and downloading it."""

import hashlib
import io
import json
from collections.abc import AsyncIterator, Buffer
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID, uuid4
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from gawah import db
from gawah.errors import ApiError
from gawah.features.account import SignedInOwner, require_owner
from gawah.features.memory import RebuiltMemories
from gawah.features.recall import read_answer

CHUNK_BYTES = 1024 * 1024
EVENTS_AT_ONCE = 500
ANSWERS_AT_ONCE = 50
MOST_ATTEMPTS = 5
KEPT_FOR = timedelta(hours=24)

# Some records, and where to go on reading. None means that was the last of them.
type Page = tuple[list[dict[str, object]], tuple[object, ...] | None]


def _reply(
    export_id: UUID, status: str, requested_at: datetime, finished_at: datetime | None = None
) -> dict[str, str | None]:
    expires_at = finished_at + KEPT_FOR if finished_at else None
    return {
        "exportId": str(export_id),
        "status": status,
        "requestedAt": requested_at.astimezone(UTC).isoformat(),
        "expiresAt": expires_at.astimezone(UTC).isoformat() if expires_at else None,
    }


async def start_export(
    pool: db.Pool, owner: SignedInOwner, now: datetime
) -> dict[str, str | None]:
    """Fixes what the export will contain. If one is already active, returns that one."""
    # Alone: a running upload already has its numbers but is not saved yet. Without waiting
    # for it, its events would be below the cutoff and still missing when we look.
    async with db.owner_transaction(pool, owner.user_id, owner.erase_epoch, alone=True) as conn:
        active = await (
            await conn.execute(
                "SELECT id, status, requested_at FROM export_jobs"
                " WHERE status IN ('QUEUED', 'RUNNING')"
            )
        ).fetchone()
        if active is not None:
            return _reply(*active)
        # One file per owner, or repeated exports could fill the database.
        await conn.execute("DELETE FROM export_jobs")
        export_id = uuid4()
        # The cutoff is the column's default: the next number of the shared sequence.
        await conn.execute(
            "INSERT INTO export_jobs (user_id, id, requested_at) VALUES (%s, %s, %s)",
            (owner.user_id, export_id, now),
        )
    return _reply(export_id, "QUEUED", now)


async def export_status(
    pool: db.Pool, owner: SignedInOwner, export_id: UUID, now: datetime
) -> dict[str, str | None]:
    async with db.owner_transaction(pool, owner.user_id, owner.erase_epoch) as conn:
        found = await (
            await conn.execute(
                "SELECT id, status, requested_at, finished_at FROM export_jobs"
                # An expired file is gone for the owner even before the worker deletes it.
                " WHERE id = %s AND (finished_at IS NULL OR finished_at > %s)",
                (export_id, now - KEPT_FOR),
            )
        ).fetchone()
    if found is None:
        raise ApiError(404, "NOT_FOUND", "Not found.")
    return _reply(*found)


async def file_size(pool: db.Pool, owner: SignedInOwner, export_id: UUID) -> int:
    async with db.owner_transaction(pool, owner.user_id, owner.erase_epoch) as conn:
        row = await (
            await conn.execute(
                "SELECT coalesce(sum(octet_length(content)), 0)::bigint FROM export_chunks"
                " WHERE export_id = %s",
                (export_id,),
            )
        ).fetchone()
    assert row is not None
    size: int = row[0]
    return size


async def read_file(
    pool: db.Pool, owner: SignedInOwner, export_id: UUID, size: int
) -> AsyncIterator[bytes]:
    """Each piece is its own transaction, so an erase can start in between. The next piece is
    then refused, and the browser sees that it got fewer bytes than we announced."""
    sent = number = 0
    while sent < size:
        async with db.owner_transaction(pool, owner.user_id, owner.erase_epoch) as conn:
            row = await (
                await conn.execute(
                    "SELECT content FROM export_chunks WHERE export_id = %s AND number = %s",
                    (export_id, number),
                )
            ).fetchone()
        if row is None:
            raise ApiError(404, "NOT_FOUND", "Not found.")
        # Outside the transaction: a slow download must not hold the owner lock.
        yield row[0]
        sent, number = sent + len(row[0]), number + 1


@dataclass(frozen=True)
class ClaimedExport:
    """An export this worker may write, for as long as its token is the newest."""

    token: UUID
    user_id: UUID
    export_id: UUID
    cutoff: int
    requested_at: datetime
    attempts: int
    erase_epoch: int


class LeaseLost(Exception):
    """Another worker took the export over, or it was erased."""


async def claim_export(pool: db.Pool) -> ClaimedExport | None:
    token = uuid4()
    async with pool.connection() as conn:
        found = await (
            await conn.execute("SELECT * FROM claim_export(%s)", (token,))
        ).fetchone()
    return None if found is None else ClaimedExport(token, *found)


@asynccontextmanager
async def _leased(pool: db.Pool, job: ClaimedExport) -> AsyncIterator[db.Connection]:
    """Each step is its own short transaction, so an erase never waits for the whole export."""
    async with db.owner_transaction(pool, job.user_id, job.erase_epoch) as conn:
        renewed = await conn.execute(
            "UPDATE export_jobs SET lease_until = clock_timestamp() + interval '60 seconds'"
            " WHERE id = %s AND lease_token = %s",
            (job.export_id, job.token),
        )
        if renewed.rowcount != 1:
            raise LeaseLost
        yield conn


class Pieces(io.RawIOBase):
    """The ZIP is written into this, and comes out in pieces small enough for one row."""

    def __init__(self) -> None:
        self._waiting = bytearray()
        self._taken = 0

    def writable(self) -> bool:
        return True

    def write(self, data: Buffer, /) -> int:
        self._waiting += data
        return memoryview(data).nbytes

    def take(self, *, everything: bool = False) -> list[tuple[int, bytes]]:
        """The full pieces with their numbers, and with everything=True the short last one."""
        taken = []
        while len(self._waiting) >= CHUNK_BYTES or (everything and self._waiting):
            taken.append((self._taken, bytes(self._waiting[:CHUNK_BYTES])))
            del self._waiting[:CHUNK_BYTES]
            self._taken += 1
        return taken


class Snapshot:
    """Reads what the owner had at the cutoff. Row-level security keeps it to their own rows."""

    def __init__(self, job: ClaimedExport) -> None:
        self._job = job
        self._memories = RebuiltMemories(job.user_id)

    async def events(self, conn: db.Connection, after: tuple[object, ...] | None) -> Page:
        rows = await (
            await conn.execute(
                "SELECT captured_at, id, public_id, device_id, event_id, sequence,"
                " utc_offset_minutes, local_date, payload FROM events"
                " WHERE record_no < %s AND (captured_at, id) > (%s::timestamptz, %s::bigint)"
                " ORDER BY captured_at, id LIMIT %s",
                (self._job.cutoff, *(after or ("-infinity", 0)), EVENTS_AT_ONCE),
            )
        ).fetchall()
        records: list[dict[str, object]] = []
        for captured_at, _, public_id, device_id, event_id, sequence, offset, day, text in rows:
            self._memories.add(public_id, day, text)
            records.append(
                {
                    "eventId": str(public_id),
                    "deviceId": str(device_id),
                    "deviceEventId": event_id,
                    "sequence": sequence,
                    "capturedAt": captured_at.astimezone(
                        timezone(timedelta(minutes=offset))
                    ).isoformat(),
                    "text": text,
                }
            )
        return records, rows[-1][:2] if len(rows) == EVENTS_AT_ONCE else None

    async def memories(self, _: db.Connection, after: tuple[object, ...] | None) -> Page:
        """Comes after the events. The live memories may already use newer ones, so we
        work them out again from only the events we exported."""
        return self._memories.records(), None

    async def devices(self, conn: db.Connection, after: tuple[object, ...] | None) -> Page:
        rows = await conn.execute(
            "SELECT id, registered_at, CASE WHEN revoked_at <= %s THEN revoked_at END"
            " FROM devices WHERE record_no < %s ORDER BY record_no",
            (self._job.requested_at, self._job.cutoff),
        )
        return [
            {
                "deviceId": str(device_id),
                "registeredAt": registered_at.isoformat(),
                "revokedAt": revoked_at and revoked_at.isoformat(),
            }
            for device_id, registered_at, revoked_at in await rows.fetchall()
        ], None

    async def switches(self, conn: db.Connection, after: tuple[object, ...] | None) -> Page:
        rows = await conn.execute(
            "SELECT device_id, version, switch_on, reported_at FROM switch_reports"
            " WHERE record_no < %s ORDER BY record_no",
            (self._job.cutoff,),
        )
        return [
            {
                "deviceId": str(device_id),
                "version": version,
                "state": "on" if is_on else "off",
                "reportedAt": reported_at.isoformat(),
            }
            for device_id, version, is_on, reported_at in await rows.fetchall()
        ], None

    async def answers(self, conn: db.Connection, after: tuple[object, ...] | None) -> Page:
        rows = await (
            await conn.execute(
                "SELECT record_no, id FROM answers WHERE record_no < %s AND record_no > %s"
                " ORDER BY record_no LIMIT %s",
                (self._job.cutoff, *(after or (0,)), ANSWERS_AT_ONCE),
            )
        ).fetchall()
        found = [await read_answer(conn, answer_id) for _, answer_id in rows]
        return (
            [answer for answer in found if answer is not None],
            rows[-1][:1] if len(rows) == ANSWERS_AT_ONCE else None,
        )


async def _save(conn: db.Connection, job: ClaimedExport, pieces: list[tuple[int, bytes]]) -> None:
    for number, content in pieces:
        await conn.execute(
            "INSERT INTO export_chunks (user_id, export_id, number, content)"
            " VALUES (%s, %s, %s, %s)",
            (job.user_id, job.export_id, number, content),
        )


async def write_export(pool: db.Pool, job: ClaimedExport) -> None:
    async with _leased(pool, job) as conn:
        # Left by a worker that died halfway.
        await conn.execute("DELETE FROM export_chunks WHERE export_id = %s", (job.export_id,))
    snapshot, pieces = Snapshot(job), Pieces()
    zip_time = job.requested_at.astimezone(UTC).timetuple()[:6]
    files: dict[str, dict[str, object]] = {}
    with ZipFile(pieces, "w", ZIP_DEFLATED) as archive:
        for name, read_page in (
            ("events.jsonl", snapshot.events),
            ("memories.jsonl", snapshot.memories),
            ("devices.jsonl", snapshot.devices),
            ("switches.jsonl", snapshot.switches),
            ("answers.jsonl", snapshot.answers),
        ):
            count, checksum = 0, hashlib.sha256()
            entry = ZipInfo(name, zip_time)
            entry.compress_type = ZIP_DEFLATED
            with archive.open(entry, "w", force_zip64=True) as file:
                after, more = None, True
                while more:
                    async with _leased(pool, job) as conn:
                        records, after = await read_page(conn, after)
                        for record in records:
                            line = json.dumps(record, ensure_ascii=False).encode() + b"\n"
                            file.write(line)
                            checksum.update(line)
                        await _save(conn, job, pieces.take())
                    count += len(records)
                    more = after is not None
            files[name] = {"records": count, "sha256": checksum.hexdigest()}
        manifest = {"requestedAt": job.requested_at.astimezone(UTC).isoformat(), "files": files}
        entry = ZipInfo("manifest.json", zip_time)
        entry.compress_type = ZIP_DEFLATED
        archive.writestr(entry, json.dumps(manifest, indent=2))
    async with _leased(pool, job) as conn:
        await _save(conn, job, pieces.take(everything=True))
        await conn.execute(
            "UPDATE export_jobs SET status = 'READY', finished_at = clock_timestamp(),"
            " lease_token = NULL WHERE id = %s",
            (job.export_id,),
        )


async def _give_up(pool: db.Pool, job: ClaimedExport) -> None:
    async with _leased(pool, job) as conn:
        await conn.execute("DELETE FROM export_chunks WHERE export_id = %s", (job.export_id,))
        await conn.execute(
            "UPDATE export_jobs SET status = 'FAILED', lease_token = NULL WHERE id = %s",
            (job.export_id,),
        )


async def write_next_export(pool: db.Pool) -> bool:
    """Writes one waiting export. Returns False if there is none."""
    job = await claim_export(pool)
    if job is None:
        return False
    try:
        if job.attempts > MOST_ATTEMPTS:
            await _give_up(pool, job)
        else:
            await write_export(pool, job)
    except LeaseLost:
        pass  # Somebody else has it now.
    return True


async def forget_event(conn: db.Connection, record_no: int) -> None:
    """Called while one event is erased, with the owner lock held alone."""
    await conn.execute(
        "DELETE FROM export_jobs WHERE status = 'READY' AND cutoff > %s", (record_no,)
    )
    # A running one may have written the event already. Without its token, that worker
    # cannot save anything more, and the export starts again from the beginning.
    restarted = await conn.execute(
        "UPDATE export_jobs SET status = 'QUEUED', lease_token = NULL, attempts = 0"
        " WHERE status = 'RUNNING' AND cutoff > %s RETURNING id",
        (record_no,),
    )
    for (export_id,) in await restarted.fetchall():
        await conn.execute("DELETE FROM export_chunks WHERE export_id = %s", (export_id,))


async def delete_expired_export(pool: db.Pool, now: datetime) -> bool:
    """Deletes one file that is older than 24 hours. Returns False if there is none."""
    async with pool.connection() as conn:
        found = await (
            await conn.execute("SELECT * FROM next_expired_export(%s)", (now - KEPT_FOR,))
        ).fetchone()
    if found is None:
        return False
    owner_id, export_id, erase_epoch = found
    async with db.owner_transaction(pool, owner_id, erase_epoch) as conn:
        await conn.execute("DELETE FROM export_jobs WHERE id = %s", (export_id,))
    return True


def routes(pool: db.Pool) -> APIRouter:
    router = APIRouter(prefix="/v1/exports")
    signed_in_owner = require_owner(pool)

    @router.post("", status_code=202)
    async def post_export(
        owner: SignedInOwner = Depends(signed_in_owner),
    ) -> dict[str, str | None]:
        return await start_export(pool, owner, datetime.now(UTC))

    @router.get("/{export_id}")
    async def get_export(
        export_id: UUID, owner: SignedInOwner = Depends(signed_in_owner)
    ) -> dict[str, str | None]:
        return await export_status(pool, owner, export_id, datetime.now(UTC))

    @router.get("/{export_id}/file")
    async def download(
        export_id: UUID, owner: SignedInOwner = Depends(signed_in_owner)
    ) -> StreamingResponse:
        export = await export_status(pool, owner, export_id, datetime.now(UTC))
        if export["status"] != "READY":
            raise ApiError(409, "EXPORT_NOT_READY", "The export is not ready.", retryable=True)
        size = await file_size(pool, owner, export_id)
        return StreamingResponse(
            read_file(pool, owner, export_id, size),
            media_type="application/zip",
            headers={
                "Content-Length": str(size),
                "Content-Disposition": 'attachment; filename="gawah-export.zip"',
                "Cache-Control": "no-store",
            },
        )

    return router
