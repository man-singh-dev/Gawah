# Gawah

**No memory without a witness.**

## What it does

Gawah is the memory service and web client for Chronis, a wearable that listens with its owner's permission: it stores what the owner said, answers questions from fixed rules (no language model), and shows the exact words behind every answer. **Capture stops when the switch is off:** the server refuses the device even if it keeps sending. **Owners can export and erase:** an export is a fixed snapshot, and an erase also beats uploads already in flight. **Bystanders are not profiled:** there are no person pages and no cross-user lookups.

![A Gawah answer shown beside the transcript lines that support it](docs/screenshot.png)

## Setup

You need Docker with Compose. Nothing else has to be installed.

```bash
docker compose up --build              # the one command: app on http://localhost:8080
docker compose run --rm app seed       # two demo users; prints their logins
docker compose run --rm test           # type check and tests on a real PostgreSQL
docker compose run --rm verify-audit   # check the erase audit log
```

Run `seed` while the app is up. Then log in as Asha and ask "What did I decide last Tuesday?". Random keys and database passwords are created on first start and kept in a Docker volume, so the repository holds no secrets.

## Architecture

```mermaid
flowchart LR
  D[Wearable<br/>keeps events until acknowledged] -->|signed batches| A
  W[Web client] -->|owner token| A
  subgraph J[One image, two roles]
    A[API]
    K[Worker<br/>memories, exports, unfinished erases]
  end
  A -->|one transaction| P[(PostgreSQL<br/>data, jobs, export files)]
  K --> P
```

It is one Python application (FastAPI) and one PostgreSQL 18 database, because an erase must remove events, memories, citations, jobs and export files together, and one transaction can do that. I rejected microservices with Kafka and Redis (erase would have to reach several stores, and a retained log keeps erased words) and event sourcing (an append-only history conflicts with the right to erase). The price is a single point of failure and a limit on write throughput. The database also enforces the main promises itself, with forced row-level security and a rule that no memory can be saved without a source.

When something fails, the device is the retry queue. An event is acknowledged only after commit, so after a lost reply or a crashed app the device simply sends it again. If the database is down, the API answers `503` and acknowledges nothing. If the worker dies, its task is still stored: a derivation runs again, an export is taken over after a 60-second lease, and an interrupted erase is finished. Under heavy load, separate limits for each kind of work return `429` or `503`, so uploads cannot block erase or login. Losing the disk loses the data: this demo has no replica or backup.

### Why these tools

- **PostgreSQL:** row-level security, foreign keys and locks keep the promises even if the Python code has a bug. MongoDB has no foreign keys, and MySQL has no built-in row-level security.
- **Python and FastAPI:** short, readable code. Java is faster, but needs more of it.
- **Plain SQL, no ORM:** the order of locks matters, so it must be visible.
- **Plain HTML and JavaScript:** one page needs no framework or build step.

## Design decisions

### Ordering and duplicates
An event is unique by user, device and event ID, inserted with `ON CONFLICT DO NOTHING`, and ordered by capture time, device, sequence number and event ID. I rejected "check, then insert", because two identical batches can both see nothing there, and ordering by arrival, because an event can arrive days late. Sequence numbers alone fail too, since they restart after a device reset. The cost is that order depends on the device's clock.

### Same event ID, different payload
The first version stays and the new one is reported as `conflict`; only its fingerprint and time are kept. I rejected "last version wins", because a resend could silently rewrite the evidence behind an old answer. Payload, capture time and sequence number all count as content. The cost is that a wrong transcript must be erased and sent again under a new ID.

### Payload size limit
One event holds at most 8,192 bytes of UTF-8, and a batch at most 200 events and 2 MiB. That is roughly ten minutes of English speech, or three to four minutes of Hindi, which uses more bytes per character. A limit in characters would not bound storage in the same way. The cost is that the device must split long speech, which also keeps citations precise.

### Memories after an erase
Affected memories are recomputed from the remaining events, in the same transaction as the erase. Answers store the question and citations, never the answer text, so a quote cannot survive inside an old answer. Deleting every memory that used the event would be wrong (a habit seen on five days is still true on four), and so would keeping any memory with a source left (three days dropping to two is no longer a repeat). The cost is a slower erase, and old answers can change or lose their evidence.

### Shared entities
I built no shared entities: nothing is linked between users, so Asha and Bilal mentioning Ravi share nothing in the database. I rejected a shared row with a readable name (one query mistake exposes a contact) and a plain hash of the name (names are easy to guess). Even an erase receipt saying "3 of 5 entities deleted" would reveal that someone else mentions the other two. The cost is that Gawah cannot tell that two spellings mean one person.

### Erase against ingestion
Erase first commits a short transaction that raises the owner's "erase epoch" and revokes devices, then deletes under an exclusive per-owner lock. Uploads hold the same lock in shared mode and compare the epoch again before commit. Checking the device only once would let an upload pass, wait out the erase and then commit, and an in-memory Python lock fails with two processes. An upload can still slip in just before the erase takes its lock; it is told `stored` and then deleted by that erase.

### Token type
Login returns a random 256-bit opaque token, stored only as a SHA-256 hash and valid for 24 hours; passwords use Argon2id. I rejected JWTs because one stays valid until it expires, while logout must work at once. The cost is a database lookup on each request. The browser keeps the token only in memory, so a reload logs you out.

### What "last Tuesday" means
It is the most recent Tuesday **strictly before** the day of the words. Said on **Friday 1 January 2027**, it means 29 December 2026. Said on **Tuesday 29 December 2026**, it means 22 December, never today. Inside an event, the event's local date is the anchor; in a question, `askedAt` with its offset is. Some people mean "the Tuesday of last week", so every answer shows the date it used. "This week", "next week", "next month", "on Tuesday" and written dates are not understood.

## Loophole review

For each fix, one commit adds a failing test and a later one adds the fix. Loopholes 1 to 6 were attacks planned during design, so the weak versions were built to prove each check was needed.

| # | Brief question: what I tested | Before → after | Test | Commits |
|---|---|---|---|---|
| 1 | Other users' data: query with no user filter | 1 of Asha's rows → 0 | `test_rls_blocks_unfiltered_query` | `84dab98` → `fd0b727` |
| 2 | Replay: old buffer sent after an erase | `stored` → `CAPTURED_BEFORE_ERASE` | `test_old_buffer_after_erase` | `75d1dba` → `48d825b` |
| 3 | Crafted input: 8,100 bytes of Chinese text | `503` → stored | `test_hostile_input` | `aac5182` → `194feec` |
| 4 | Secrets in errors: sign-up with no email | Password echoed → field name only | `test_log_canary` | `e88380b` → `2e11dfb` |
| 5 | Audit tampering: newest entry deleted | Unnoticed → reported | `test_audit_tamper` | `7d42da1` → `9a0a2b2` |
| 6 | Race: one erase sent 8 times at once | 8 audit entries → 1 | `test_same_erase_twice` | `173089f` → `a43c5e4` |
| 7 | Switch: second device sends off-period words | `stored` → `CAPTURED_WHILE_OFF` | `test_second_device_cannot_bypass_off` | `e52dada` → `7d98b54` |

### Erased words could come back (2)
The old event came from a newly registered wearable. Duplicates are detected per device, and a full erase also removes the hashes of erased IDs, so the old words looked new. The fix saves the time of the last erase and refuses anything captured at or before it. The cost is that genuine backlog from before an erase can never be uploaded.

### An error repeated a password (4)
I sent `{"password": "CANARY-password"}`, and FastAPI's default validation error repeats the rejected input in its `422` reply. My own handler now returns only an error code and field names. It also hides the names of unknown fields, since the sender chooses them. The same test now checks the PostgreSQL log settings, because a failed insert can write a transcript into the server log.

### One erase ran eight times (6)
All eight copies had the same `requestId`. The lock made them wait their turn, and each still ran when its turn came. The fix asks again, after taking the lock, whether the request is unfinished. All eight replies now show the same receipt.

### A new wearable could bypass the off switch (7)
This one was a real mistake in my first design. I checked each event only against the switch history of the device that sent it, so a newly registered wearable had nothing against it. For words older than the device, the server now checks all the owner's other devices too. The cost is that some genuine backlog is refused. The full story is in [DECISION.md](DECISION.md).

### Other notes
Loophole 3 broke because a PostgreSQL index entry has a size limit below my payload limit; the index now holds a SHA-256 hash. The worst part was that the error was marked retryable, so a wearable would have resent it forever. Loophole 5 broke because the remaining chain still links correctly after its end is cut off, so each entry's code is now also written to a file outside the database.

Other attacks did not break: swapped IDs returned `404`, a replayed "on" after "off" returned `409`, a changed signed request returned `401`, and HTML in an event was shown as plain text (checked by hand in Chrome).

## Three weakest parts

1. **Recall is strict and English only.** Owners who paraphrase or speak Hindi get "no support" or no memory; next I would collect the misses and add tested rules for them.
2. **In Docker, all visitors share one address.** Every user shares the limit of 50 login attempts per 15 minutes, and anyone can lock an owner's email out for that long; next I would put a trusted proxy in front and count by the real address.
3. **The audit protection sits on the same machine as the data.** Someone holding the audit key and the outside code file can rewrite history for every owner; next I would send each code to a separate write-once service and keep keys in a key manager.

## Sources and tools

- Chronis: [home](https://chronis.in/), [how it works](https://chronis.in/how-it-works), [ethics](https://chronis.in/ethics), [locket](https://chronis.in/locket)
- PostgreSQL 18: [explicit locking](https://www.postgresql.org/docs/18/explicit-locking.html), [row security](https://www.postgresql.org/docs/18/ddl-rowsecurity.html), [isolation](https://www.postgresql.org/docs/18/transaction-iso.html), [logging](https://www.postgresql.org/docs/18/runtime-config-logging.html)
- [Python 3.14](https://docs.python.org/3.14/), [FastAPI](https://fastapi.tiangolo.com/), [Pydantic](https://docs.pydantic.dev/), [psycopg 3](https://www.psycopg.org/psycopg3/docs/), [argon2-cffi](https://argon2-cffi.readthedocs.io/)
- AI tools: I used antigravity for some parts

The decision I got wrong at first is in [DECISION.md](DECISION.md).
