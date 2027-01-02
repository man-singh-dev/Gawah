# Gawah: design document

**No memory without a witness.**

Gawah is the memory service and web client for Chronis, a wearable that listens with its owner's permission. It remembers what the owner said, answers questions about it, and shows the exact words behind every answer. If the words are erased, the answer goes too.

| Chronis promises | How Gawah keeps it |
|---|---|
| Capture stops when the switch is off | The server refuses the device, even if the device keeps sending |
| Owners can export and erase their data | Export is a fixed snapshot. Erase also defeats requests already in flight |
| Bystanders are not profiled | No person pages, no cross-user lookups, no readable names in shared data |

> **Status:** built, except linking shared names and the load tests. Results marked *prototype* come from a small Python and SQL test on PostgreSQL 16, made before the app. Results marked *app* come from the finished app on PostgreSQL 18.7. A ticked box in [section 11](#11-tests-that-prove-it) means that test passes.

**What is different here**

1. **No language model in the answer path.** Answers are assembled from stored quotes by fixed rules, so the same question on the same data gives the same answer. It cannot invent one.
2. **Answers are not stored as text.** Gawah stores the question and its citations, then writes the sentence when you open it. An erased quote has nowhere to hide.
3. **The database enforces the promises.** A bug in the Python code still cannot save a memory without a source or cite another user's event.

## 1. Run it

Needs Docker with Compose.

```bash
docker compose up --build            # the one setup command: app on http://localhost:8080
docker compose run --rm app seed     # two users, devices, events
docker compose run --rm test         # all tests, against a real PostgreSQL
docker compose run --rm verify-audit # checks that no erase receipt was changed or removed
```

On first start, a small setup container creates random keys and database passwords in a Docker volume. Nothing secret is in the repository, and there are no default passwords. Deleting that volume makes every registered device invalid.

Each seed run creates new users, because an erased owner correctly refuses old events. The seed command prints the demo logins. The dates count back from the day you run it, so "last Tuesday" always works. Run on Friday 1 January 2027, it creates:

| Seeded data | What it shows |
|---|---|
| Asha, Tue 29 Dec: "I decided to take the Pune job." | "What did I decide last Tuesday?" gives a cited answer |
| Asha, 2, 14 and 29 Dec: "I should drink more water." | A repeat: 3 days inside 30 |
| Asha, 31 Oct, 14 Nov and 30 Nov: "I need to stretch." | Not a repeat: those dates span 31 calendar days |
| Asha, 21 Dec: "I will call Ravi about the flat.", sent last | A late event lands in its correct place |
| Bilal: "I decided to lend Ravi the camera." | Both users mention Ravi. Asha asking about a camera gets "no support" |

### What is built

| Part | What it does | Where |
|---|---|---|
| Accounts | Sign up, log in, log out, login limits | `features/account.py`, `security.py` |
| Wearables | Register, signed requests, new secret, revoke, on/off switch | `features/device.py` |
| Uploads | Batches, duplicates, conflicts, limits, refusals | `features/capture.py`, `body.py` |
| Memories | Decisions, intentions and repeats, each with its source | `rules/memory.py`, `features/memory.py` |
| Questions | Dates, words, cited answers, "no support" | `rules/question.py`, `rules/time.py`, `rules/answer.py`, `features/recall.py` |
| Erase | One event or everything, finished by the worker after a crash | `features/erase.py` |
| Export | A ZIP with a fixed cutoff, deleted after 24 hours | `features/export.py` |
| Audit | Chained receipts, and codes kept outside the database | `features/audit.py` |
| Locks and transactions | The owner fence from section 3 | `fence.py`, `db.py` |
| Worker | Unfinished erases, memories, exports, expired exports | `worker.py` |
| Web page | All of the above, and a demo wearable | `web/` |
| Setup, demo data | Random keys and passwords, two demo users | `setup.py`, `seed.py` |

The database has 18 migrations. The tests make 83 checks, because some tests run once per case.

**Not built:** linking names between users (section 5), load tests (section 10), a list of all memories, and anything that handles sound. The wearable's text arrives ready-made.

## 2. Architecture

**One Python application, one PostgreSQL database, and the device as the retry queue.**

```mermaid
flowchart LR
  D[Wearable<br/>keeps events until acknowledged] -->|batches| A
  W[Web client] -->|owner token| A
  subgraph J[Same image, two roles]
    A[api]
    K[worker<br/>memories, exports, unfinished erases]
  end
  A -->|one transaction| P[(PostgreSQL<br/>data, jobs, export files)]
  K --> P
  J -->|one code per erase| F[(File outside<br/>the database)]
```

An event is acknowledged only after it is committed. Because resending is harmless, any failure before that point has the same cure: the device sends it again.

### Options considered

| Option | Strength | Why not |
|---|---|---|
| Microservices, Kafka, Redis | Highest ingest ceiling | Erase must then reach several stores, and a retained log keeps erased words. Duplicates and partial erases become our problem |
| Event sourcing | Full history, easy replay | An append-only history conflicts directly with the right to erase |
| **Modular monolith on PostgreSQL** | One transaction covers data, jobs and erase | **Chosen.** The database is the ceiling, and section 10 covers raising it |

We keep the best part of each rejected option. From queues: retries and work that survives a crash. From event sourcing: memories can always be rebuilt from events.

### Technology

We asked three questions about each tool. Does it help keep a promise? Does it add another place where erased words could stay? Can one person explain it?

| Need | Chosen | Why | Not chosen, and why |
|---|---|---|---|
| Language | Python 3.14, with type hints checked by `mypy --strict` | Short, readable code, and a good fit for later speech and language features | Java: faster and with stronger types, but more code. The hard guarantees live in PostgreSQL either way |
| Web layer | FastAPI, Pydantic, Uvicorn | Small and async, so requests that wait for a lock do not block others. Checks input types. Several defaults must be changed, see below | Django: its ORM, admin and sessions are parts we would not use |
| Database | PostgreSQL 18.7 | See "How the database was chosen" | See there |
| Database access | `psycopg` 3 with its async pool and plain SQL | Lock order and statement order matter here, so they must be visible | An ORM: it decides when SQL runs, and hides it |
| Database changes | Numbered SQL files and a small runner | They stay plain SQL and easy to explain | A migration tool: most of ours is policies, triggers and functions, which we would write as SQL anyway |
| Background work | A worker that reads jobs from PostgreSQL | A job is saved or erased in the same transaction as its data | Redis, Celery or Kafka: a second store that could keep erased words |
| Passwords | Argon2id from `argon2-cffi` | Slow and uses a lot of memory on purpose, so guessing is expensive | SHA-256: made to be fast, which helps an attacker. We use it only for long random tokens |
| Login | Random tokens, stored as a hash | Logout works at once | JWT: stays valid until it expires |
| Wearable requests | HMAC-SHA256 signatures | The secret is never sent, and a changed request is refused | Sending the secret each time: one captured request would be enough to pretend to be the wearable |
| Answers | Fixed rules and stored quotes | The same question gives the same answer, with a source | A language model: it can invent a memory, and would be another system that sees private words |
| Web page | Plain HTML, CSS and JavaScript modules | No build step, no outside code in a page that shows private words | React or similar: too much for one page |
| Running it | Docker Compose | One command starts everything, with the same PostgreSQL for tests | Kubernetes: nothing here needs more than one computer |
| Packages | `uv` with a lock file | Every computer gets exactly the same versions | `pip` with loose versions: a later install could differ |
| Tests | `pytest` on a real PostgreSQL | Locks and row-level security cannot be tested any other way | SQLite or a fake database: would pass without proving anything |

**Main cost:** Python handles fewer requests per process. The answer is to run more processes, which works because no lock lives in Python. The demo runs one API process and one worker.

### How the database was chosen

The promises decided it. Each one needs something from the database:

| Promise | What the database must do | PostgreSQL feature we use |
|---|---|---|
| Nobody sees another owner's words | Filter rows even if our code forgets | Forced row-level security on all 18 owner tables |
| No memory without a source | Check at the end of the transaction, when both rows exist | Deferred constraint triggers |
| An erased quote leaves every answer | Delete what depends on it | Foreign keys with `ON DELETE CASCADE` |
| No upload survives an erase | Make them wait for each other, across processes | Advisory locks that end with the transaction |
| The same event is stored once | Refuse a second copy, even at the same moment | Unique key with `ON CONFLICT DO NOTHING` |
| Erase removes everything together | Hold data, jobs and export files | One transaction over all tables, files included |
| Questions find other forms of a word | Search by word stem | Built-in text search |

| Rejected | The reason |
|---|---|
| MySQL | No built-in row-level security and no deferred constraints, so two promises would depend on our Python code |
| SQLite | One writer at a time for the whole file, and no row-level security |
| MongoDB | No foreign keys, so nothing in the database would stop a citation without its source |
| A vector database | It finds the *nearest* text, even when nothing really matches, and we prefer "no support". It is also another copy of private words to erase |
| A graph database | Our links are only two steps long: answer, memory, event. Ordinary foreign keys do that, and a second store makes erase harder |
| A separate search engine | Another copy of private words to erase |

**Cost:** one point of failure, and a limit on writes. Section 10 says what to do when that limit is reached. Version 18.4 or later is needed, because 18.4 fixes a bug with deferred foreign keys.

Text search has no index of its own yet. It reads only the signed-in owner's memories, which is fine for the demo. Large accounts are not measured.

### Python and FastAPI traps

Each of these was seen in a small test, not assumed.

| Default behaviour | Why it matters | What we do |
|---|---|---|
| A `422` reply repeats the rejected input | Transcript or password text appears in an error | Our own handler returns field names only |
| A `datetime` field accepts `1767000000`, a bare date, no offset and `+19:00` | The local day is wrong, so "last Tuesday" is wrong | Take a string and parse it with one strict function |
| Strict mode on that field also rejects **valid** ISO times sent as JSON | Every real event fails | Same: string plus our own parser |
| `"1"` is accepted as the number 1, and unknown fields are ignored | Hidden mistakes, ignored `userId` | `strict=True`, `extra="forbid"` |
| `json` keeps the last of two repeated keys | The signed body can be read in two ways | `object_pairs_hook` that refuses repeats |
| A broken surrogate crashes on encoding, NUL fails in `psycopg` | `500` instead of a clear error | Check text before it reaches the database |
| Password hashing inside an async function blocked everything for about 130 ms | A few logins freeze all uploads | `asyncio.to_thread`, with a limit on how many run together |

Two more rules. Each process has 10 database connections, and uploads may use 6 of them and questions 3, so a login or an erase can still get one. At most 4 passwords are checked at once. And no lock that protects data lives in Python memory, because the API and the worker are separate processes.

## 3. The owner fence

Most hard requirements are races: erase against upload, switch-off against upload, export against upload. One mechanism settles them all.

Every transaction that touches an owner's data first takes a PostgreSQL advisory lock for that owner:

| Operation | Lock |
|---|---|
| Ingest, ask, derive memories, write an export chunk | **shared**: many at once |
| Erase, erase one event, start an export | **exclusive**: alone |

A switch change takes the owner lock shared and the device lock exclusive. Building memories takes the owner lock shared and that owner's derive lock exclusive, so two workers cannot build the same memory. A question that processes waiting tasks does the same.

Different owners never wait for each other, apart from rare hash collisions that cost only a short wait.

```sql
-- Ingest. READ COMMITTED, and the lock is its own statement.
SELECT set_config('app.user_id', :owner, true);
SELECT pg_advisory_xact_lock_shared(hashtextextended('owner:'  || :owner,  0));
SELECT pg_advisory_xact_lock_shared(hashtextextended('device:' || :device, 0));
SELECT erase_epoch, erased_until FROM owner_state;              -- epoch must equal the one seen at sign-in check
SELECT switch_on, revoked_at FROM devices WHERE id = :device;   -- fresh read, after the wait
INSERT INTO events (...) VALUES (...) ON CONFLICT DO NOTHING;   -- rows sorted by event_id
INSERT INTO derive_tasks (...) VALUES (...);
SELECT erase_epoch FROM owner_state;                            -- did an erase start meanwhile?
COMMIT;
```

Five details make it correct:

- **Lock, then read.** Each `READ COMMITTED` statement sees fresh data. Under `REPEATABLE READ` the snapshot would predate the wait, and the device would still look valid.
- **Advisory locks, not `FOR SHARE` row locks.** A steady stream of shared row locks can starve an erase. Advisory locks queue fairly.
- **Fixed order:** owner, device, derive, entities, audit. This avoids deadlocks between these locks. A deadlock error is still retried, up to 3 times.
- **The erase epoch covers every write, not only uploads.** Each request notes the owner's epoch when it is authenticated and compares it under the lock. Without this, a device registration already in progress could finish after the erase and leave a working device behind. Only the erase itself skips the comparison: it is what raises the epoch, so a retry would otherwise be refused because of its own first attempt.
- **`lock_timeout` is 5 seconds** for uploads. A blocked upload gets `503` and the device retries, so one owner's erase cannot hold every connection.

## 4. When things fail

| What fails | Options | Chosen | Result |
|---|---|---|---|
| Response lost after commit | Exactly-once delivery; idempotent writes | Unique key `(user, device, event_id)` | Resend returns `duplicate`, one row |
| Identical batches at the same moment | Check then insert; lock; unique key | `ON CONFLICT DO NOTHING`, sorted rows | One copy, no deadlock |
| App crashes mid-batch | Repair job; one transaction | One transaction | All or nothing, device resends |
| Database is down | Buffer in memory; queue; refuse | Refuse with `503` and `Retry-After` | Nothing is falsely acknowledged |
| Traffic spike | Unlimited queueing; autoscale; shed load | Separate limits per type of work, then `429` or `503` | Uploads cannot block erase or login |
| Worker dies mid-export | Restart by hand; lease | 60-second lease with a fresh lease token | Another worker restarts it. The old one can no longer write |
| Worker dies mid-derivation | In-memory queue; stored tasks | Task deleted in the same transaction that saves the memory | Task reappears and runs again |
| Crash during an erase | Hope; resumable erase | Devices revoked and request stored first, deletion second | Worker finishes the erase |
| Erase while an upload is running | Ignore; fence | Fence and a final check | Upload is refused, or its rows are deleted |
| Late event changes old facts | Ignore; patch; recompute | Recompute that phrase from its events | Same result in any arrival order |
| Old "on" message arrives after "off" | Last arrival wins; device clock; version | `on` must carry the current version, `off` always works | A stale message cannot restart capture |
| Code forgets a user filter | Code review; database policy | Row-level security, forced | Returns zero rows, not someone's life |
| Disk or server loss | Backups; replica | Synchronous replica in production | The demo runs one node and does not survive this |

A real wearable should wait longer after each failed try, from 1 second up to 5 minutes, with a random part so that devices do not all return at once. The demo page does not resend by itself: it shows what was not confirmed and a button to send it again.

## 5. Decisions the brief left open

### Accounts

- **Passwords:** Argon2id, 8 to 128 characters. Emails are trimmed and lower-cased, so capitals never make a second account.
- **Tokens:** random 256-bit opaque tokens, stored only as SHA-256, valid for 24 hours. We did not use JWTs because a JWT stays valid until it expires, while logout must work immediately. A JWT would save one lookup, but every request visits the database anyway.
- **In the browser:** the token is only in memory, so a reload logs you out. A script injection could still use it while the page is open, so the page has a strict content security policy and renders all user text with `textContent`.
- **Login errors** do not reveal whether an account exists. Someone else's item returns `404`, the same as a missing one.

### Devices and the switch

- The server creates the device ID and its secret. The secret is `HMAC(master key, device ID + secret version)`, shown once. The database stores only the version, so a database leak reveals no device secret. Rotating raises the version.
- **Requests are signed and never carry the secret.** The signature is HMAC-SHA256 over method, path, device ID, timestamp and the SHA-256 of the body. Requests more than 5 minutes old or ahead get `401 CLOCK_SKEW` with the server time, and the device signs again.
- **Only the device can change the switch.** The public pages describe a physical slider, so there is no owner endpoint that could turn capture on remotely. The web page signs as a simulated device. An owner who has lost a device can revoke it.
- A new device is **off** until it says otherwise.
- Every accepted switch report raises the version and is stored with the server's time. A change takes the device lock exclusively, so once "off" is confirmed, no later upload can be stored.
- While off, the whole batch is refused with `409 DEVICE_SWITCH_OFF`.
- After switching back on, events *captured* during an off period are refused as `CAPTURED_WHILE_OFF`. Otherwise a device could record while off and upload later. The off period is measured from server-recorded times, so a device that was offline when switched may lose some valid events. We prefer that error.

### Ingestion

- **Payload limit: 8 KiB of UTF-8.** That is roughly ten minutes of English speech, or three to four minutes of Hindi, which uses more bytes per letter. Anything longer should be several events, so citations stay precise.
- **Batch limit:** 200 events and 2 MiB. Anything larger gets `413`.
- **Partial success:** each event gets its own result: `stored`, `duplicate`, `conflict`, `erased` or `rejected` with a code. If every event is rejected, the status is `422`.
- **Same ID, different content: the first version stays.** The new one is reported as `conflict`. Memories already cite the original, so overwriting it would change the evidence behind old answers. We store a fingerprint and time for the conflict, never the second text. Payload, capture time and sequence number all count as content.
- **Order:** capture time, then device, sequence number and event ID. Arrival time is never used.
- **Capture time needs a UTC offset**, so we know the owner's local day. Times more than 5 minutes in the future are rejected.
- **Capture before registration is accepted**, so a device can send its backlog. The first off period starts at registration.
- **Unless another device was off.** An event older than its device is refused as `CAPTURED_WHILE_OFF` if any of the owner's other devices, revoked ones included, was off at that moment. Otherwise a newly registered device could upload what was recorded during an off period. After registration only the device's own switch counts. The cost: some genuine backlog is refused, for example from a new device that replaces one left switched off.
- **Capture before an erase is refused** with `CAPTURED_BEFORE_ERASE`. Otherwise, a wearable registered again after an erase could upload its old buffer and bring erased words back.
- **Strict input:** unknown or repeated JSON fields are rejected, so a `userId` in the body is an error, not an override. Event IDs allow 1 to 128 characters from `A-Z a-z 0-9 . _ : -`.
- **Erased events stay erased.** A hash of the event ID is kept so a resend cannot restore it. A full erase removes these hashes too.

### Memories

Text is normalised first: Unicode NFKC, lower case, `I'll`, `I'm` and `I've` written in full, punctuation and extra spaces removed. A full stop after Dr, Mr, Mrs, Ms, Prof or St does not end a sentence, so one that really ends in "st." is not split.

| Memory | Rule |
|---|---|
| `DECISION` | Sentence starts with "I decided" or "I have decided" |
| `INTENTION` | Sentence starts with "I will", "I am going to", "I promised" or "I have promised" |
| `REPEAT` | Same normalised sentence, two words or more, on at least 3 different local days within 30 calendar days, counting both ends |

- `DECISION` and `INTENTION` create one memory per sentence. `REPEAT` creates one per normalised sentence.
- 1 December to 30 December counts as within 30 days. 1 December to 31 December does not.
- A repeat cites every event on a day that belongs to some qualifying window.
- "I will **not**…" is kept word for word. If two statements disagree, both are shown, newest first. Gawah does not pick one.
- **A memory is a pure function of its events.** Memory IDs are derived from the owner, rule and source, so a rebuild gives the same IDs.
- Recomputing updates only the sources that changed. Deleting and recreating them would wipe valid citations.
- Derivation is asynchronous, but a question first processes up to 500 of that owner's waiting tasks. If more remain, the answer says it may be incomplete.

### Time

A phrase inside an event is resolved against **that event's local date**. A phrase in a question is resolved against `askedAt`, sent by the client with its offset. The server clock is never used.

| Phrase | Meaning | Anchor: Fri 1 Jan 2027 |
|---|---|---|
| **last Tuesday** | The most recent Tuesday strictly before the anchor day | 29 Dec 2026 |
| last Tuesday, said on a Tuesday | Seven days earlier, never today | said 29 Dec: 22 Dec |
| next Friday | The first Friday strictly after the anchor day | 8 Jan 2027 |
| today | The anchor day itself | 1 Jan 2027 |
| yesterday, tomorrow | One day either side | 31 Dec, 2 Jan |
| last week | The previous Monday to Sunday | 21 to 27 Dec |
| last month | The previous calendar month | December 2026 |

Some people use "last Tuesday" for the Tuesday of last week. We picked one meaning, and every answer shows the date it used.

Other phrases are not understood, such as "this week", "next week", "next month", "on Tuesday" or "29 December". "On Tuesday" can mean the last one or the next one, and Gawah does not guess.

`askedAt` follows the same limits as an event's capture time: `INVALID_TIME` without a full date, time and offset, and `TIME_OUT_OF_RANGE` before 2000 or more than 5 minutes ahead. Without this, "yesterday" asked in the year 0001 would crash.

### Asking a question

1. Find the type ("decide", "promise", "keep saying"), the dates and the remaining words. A type alone is enough: "What did I decide?" shows the decisions, newest first. With nothing to search for, or with two different dates, the status is `NEEDS_DETAIL`.
2. Search only this owner's memories. **Every** remaining word must match after stemming. "Goa" never falls back to "Pune".
3. A date matches when the words were said, or the date they refer to. The citation says which (`SAID` or `REFERS_TO`).
4. Show the newest 20 memories, and say so if there are more. Show quotes with their dates, or `NO_SUPPORT`: "I have no memory that supports an answer."

Strict matching misses some paraphrases. For a memory aid, a missed answer is better than a wrong one.

### Shared people and places

**Not built.** Nothing is linked between users, so nothing can leak this way. Section 12 C has the reasons. The tables `entities` and `entity_links` exist from the first migration and are always empty: no code adds a row. The erase code still clears them, so it would be ready. This is how linking would work:

- The shared `entities` row holds only a keyed hash of the normalised name. The readable name stays in each owner's own rows.
- A link means "same spelling", never "same person".
- No API response or export contains a shared ID or a count of other users.
- **The erase receipt reports links removed, not entities removed.** "3 of 5 entities deleted" would tell you that someone else mentions the other two.
- Names come from simple rules, such as a capitalised word after "with", "met", "call" or "in". They will miss some.

### Erase

1. Check the password, at most 10 tries per 15 minutes, and a client-supplied `requestId`. A retry with the same ID returns the first receipt and deletes nothing new.
2. **Commit at once:** raise the erase epoch, mark the devices revoked and store the erase request.
3. Take the exclusive lock. Delete every owner row in section 6 except `users`, `sessions`, `owner_state`, `erase_requests` and `erase_audit`. Remove shared entities that nobody references. Record the erase time. Write the audit entry. Commit.

An upload already running is either refused with `409`, or committed first and is deleted in step 3. Once the erase is done, its device gets `401`. While an erase is pending, everything except login, logout and the erase itself returns `409 ERASE_IN_PROGRESS`.

The account itself remains so the owner can read the receipt. The audit entry holds the user, the time and counts, plus the sequence number and hashes that make tampering visible. The counts are integer columns, so the table has no place to put text.

**Audit chain:** each entry carries an HMAC over its own fields and the previous entry's HMAC. The key is outside the database. The app role can add entries and read only the signed-in owner's. It cannot change or delete any. A chain alone does not reveal that the *newest* entries were deleted, so each hash is also added to a file outside the database, right after the commit, and shown on the owner's receipt. Lines are only added: with just the latest hash, someone could delete an entry and wait for the next erases to replace it. `docker compose run --rm verify-audit` checks both. It is its own container, because it reads every owner's entries and needs the postgres password, which the app must never have. Owners never see the sequence number, because it would reveal how many erases other people made.

**Erasing one event** needs no password, takes the exclusive lock and writes its own audit entry. It removes or recomputes the memories that used it, and their citations, in the same transaction. Finished exports that contain it are deleted and running ones restart. An answer with no citations left reads "The evidence for this answer was erased."

### Export

- Starting an export takes the exclusive lock briefly and records a **cutoff number** from a database sequence. Every stored record gets a number from that same sequence under the shared lock, so everything earlier is included and everything later is not.
- The worker may run minutes later, so it rebuilds memories from events up to the cutoff and ignores the live ones.
- Output is a ZIP with `manifest.json` (counts and checksums), events, memories, devices, switch history and answers, one JSON record per line.
- Files are stored in PostgreSQL in 1 MiB chunks, so erase deletes them in the same transaction. They expire after 24 hours, and a new export replaces the old file, so repeated exports cannot fill the database. One active export per owner: asking again while it runs returns the same one. After 5 failed tries it is marked `FAILED`, and the owner can start again.
- If data is erased after an export starts, the erase wins.

## 6. Data model

Every owner table starts its primary key with `user_id`, and its foreign keys include it. A row cannot point at another user's row. The one exception is `erase_audit`, where all owners share one numbered chain.

```mermaid
erDiagram
  users ||--|| owner_state : "has"
  users ||--o{ devices : "registers"
  devices ||--o{ switch_reports : "reports"
  devices ||--o{ events : "sends"
  events ||--o{ event_phrases : "is split into"
  events ||--o{ memory_sources : "is the witness in"
  memories ||--|{ memory_sources : "needs at least one"
  memory_sources ||--o{ answer_citations : "is cited by"
  answers ||--o{ answer_citations : "cites"
  users ||--o{ export_jobs : "starts"
  export_jobs ||--o{ export_chunks : "is stored in"
  users ||--o{ erase_requests : "asks for"
```

Follow one erased event through the picture: its `memory_sources` rows go, then the `answer_citations` that used them. The app recomputes or removes the memory in the same transaction.

### How the tables were chosen

We gave something its own table when it has its own lifetime or its own rule.

| Choice | Why | The simpler way, and what it breaks |
|---|---|---|
| `events` keep the original words, and nothing else repeats them as a quote | One place to erase | A copy of the quote in each memory: an erase could miss one |
| `event_phrases` separate from `events` | One event can hold several sentences, and a repeat is counted per sentence | One text column: a repeat inside a longer event is missed |
| `memory_sources` between memories and events | A repeat has three or more sources, and one event can support several memories | One `event_id` on the memory: a repeat could cite only one day |
| `answer_citations` point to `memory_sources`, not to events | A citation cannot outlive the link that justified it | Pointing to the event: an answer could cite a memory that no longer uses it |
| `answers` hold no answer text | The sentence is written again each time it is opened | Saved text: the erased quote stays inside it |
| `switch_reports` keep the history | We must know if the switch was off when an event was *captured* | Only the current state: words from an off period get in later |
| `owner_state` separate from `users` | The app may read and change it, but may never read `users` | One table: the app role could read password hashes |
| `erased_event_keys` hold only a hash | A resent event stays erased | Keeping the event ID or the row: something of the erased event remains readable |
| `export_chunks` in the database | An erase removes the file in the same transaction | A file on disk: it can be left behind after a crash |
| `erase_audit` has only numbers, times and hashes | The receipt cannot hold private words | A text column: sooner or later somebody writes words into it |

`event_phrases` does hold a normalised copy of each sentence for searching. It is deleted together with its event.

### All tables

| Table | Purpose |
|---|---|
| `users`, `sessions` | Accounts and hashed tokens |
| `owner_state` | Erase epoch and last erase time |
| `devices`, `switch_reports` | Identity, secret version, current switch and history |
| `events`, `event_phrases` | Original words, fingerprint, local date, normalised sentences |
| `event_conflicts`, `erased_event_keys` | Hashes only |
| `derive_tasks` | Work waiting for the worker |
| `memories`, `memory_sources` | Derived memories and their witnesses |
| `answers`, `answer_citations` | Question and citations, no answer text |
| `entities`, `entity_links` | Shared hash, private link. Always empty, see section 5 |
| `schema_migrations` | Which migrations have run |
| `export_jobs`, `export_chunks` | Status, lease, cutoff, file |
| `erase_requests`, `erase_audit` | Progress, and the content-free, chained receipt |

The API uses random public IDs. Internal row numbers, the export cutoff and the audit sequence never leave the server, because shared counters reveal other users' activity.

[`core-guarantees.sql`](core-guarantees.sql) holds the constraints that matter most:

- Deferred triggers reject a memory with no source when the transaction commits.
- A citation references `memory_sources`, so it disappears with its source.
- Row-level security is **forced** on owner tables. The app connects as a role that cannot bypass it. `users` has no such policy, because the app role may only add a user there. Reading a login goes through a function.
- Shared-entity cleanup runs in a `SECURITY DEFINER` function. Under row-level security, the app cannot see other owners' links and would wrongly think an entity is unused.

## 7. API

Errors share one shape: `{"code", "message", "retryable", "requestId"}`. Two errors carry one more value in a header: `CLOCK_SKEW` sends `Gawah-Server-Time`, and a stale or refused switch sends `Gawah-Switch-Version`.

| Method and path | Auth | Purpose |
|---|---|---|
| `POST /v1/signup`, `/v1/login`, `/v1/logout` | none, none, owner | Account and token |
| `POST /v1/devices`, `GET /v1/devices` | owner | Register (secret shown once), list |
| `POST /v1/devices/{id}/secret` | owner | Rotate the secret |
| `DELETE /v1/devices/{id}` | owner | Revoke. Its events stay |
| `PUT /v1/devices/{id}/switch` | that device | `{"state":"on","version":4}` |
| `POST /v1/events:batch` | device | Send up to 200 events |
| `GET /v1/events`, `DELETE /v1/events/{id}` | owner | Timeline by capture time, erase one |
| `POST /v1/questions`, `GET /v1/questions/{id}` | owner | Ask, reopen |
| `POST /v1/exports`, `GET /v1/exports/{id}`, `GET /v1/exports/{id}/file` | owner | Start, check, download |
| `POST /v1/erasures`, `GET /v1/erasures/{id}` | owner | Erase everything, check |
| `GET /v1/audit` | owner | Erase receipts |

There is no list of all memories. We left it out to save time: answers already show memories with their sources.

The timeline returns 50 events at a time. Pass the last event's ID as `?before=` to load older ones.

Owner requests use `Authorization: Bearer <token>`. Device requests use `Authorization: Gawah-HMAC device=<id>, ts=<unix seconds>, sig=<hex>`. The signed text is method, path, device ID, timestamp and the hex SHA-256 of the body, one per line. The key is the secret exactly as it was shown.

```json
POST /v1/events:batch
{ "events": [ {
    "eventId": "e-104", "sequence": 104,
    "capturedAt": "2026-12-29T18:20:00+05:30",
    "text": "I decided to take the Pune job." } ] }

200
{ "results": [ { "eventId": "e-104", "status": "stored" } ], "switchVersion": 4 }
```

```json
POST /v1/questions
{ "text": "What did I decide last Tuesday?", "askedAt": "2027-01-01T18:15:00+05:30" }

200
{ "status": "ANSWERED",
  "interpretedRange": { "from": "2026-12-29", "to": "2026-12-29" },
  "answer": "On Tue 29 Dec 2026 you said: \"I decided to take the Pune job.\"",
  "citations": [ { "memoryId": "…", "eventId": "…", "quote": "…", "matchedOn": "SAID" } ],
  "moreFound": false, "mayBeIncomplete": false }
```

## 8. Web client

The look comes from a **court transcript**: numbered lines, wide margins and exhibit marks. It is not a chat window. An answer sits on the left. Its witnesses sit in the right margin, and selecting a citation mark lights up the exact line in the day's transcript.

- **Colour:** paper `#F3F1E7`, ink `#1E2A2F`, ruled line `#C9CDBF`, stamp red `#A8321F` for erase and switch-off only, file green `#2F6B4F` for switch-on.
- **Type:** a typewriter face for quoted words, a plain sans serif for everything else. You can always tell the owner's words from ours. Fonts are self-hosted.
- **The switch** is the largest control on the page and states the result: "Off. Chronis cannot record."
- **Layout:** each part lies on its own light sheet. Example questions can be selected, and "Erase everything" has a red top edge.
- **Phone:** witnesses move below the answer.

| Action | While waiting | If it fails |
|---|---|---|
| Log in, sign up | Button disabled, "Checking…" | Message beside the form, email kept |
| Register device | "Creating device…" | Retry. The secret is shown only on success |
| Send events | Progress per batch | Result per event, resend only what failed |
| Switch | Shows "Turning off…", never the new state early | Returns to the last confirmed state |
| Ask | "Looking for witnesses…" | Question kept, retry |
| Export | Queued, running, ready, polled with backoff | Reason and "Start again" |
| Erase | Type `ERASE` and the password, then progress | "Not confirmed yet", checks the same request again |

"No support" is a normal answer, not an error. Everything works by keyboard, status changes are announced to screen readers, and reduced motion is respected.

The page also acts as the demo wearable and signs requests with the browser's Web Crypto, which needs `localhost` or HTTPS. The device secret and the login token stay in memory, so after a reload you log in and connect the wearable again. That gives it a new secret, because the server never shows the old one twice.

## 9. Security and privacy limits

- Logs never contain payloads, questions, names, tokens or secrets. Database errors are cleaned first, because PostgreSQL can include row values in them.
- **PostgreSQL's own log leaks too.** In the prototype, a failed insert wrote the full transcript text to the server log. The fix is `log_error_verbosity = terse`, `log_min_error_statement = panic` and `log_parameter_max_length_on_error = 0`.
- Only the health endpoint is exposed. FastAPI's `/docs`, `/redoc` and `/openapi.json` are turned off outside development.
- The demo uses HTTP on localhost. Anything else needs TLS.
- Login is rate-limited per 15 minutes: 10 attempts per email and 50 per address. Sign-ups count towards the address limit. Someone can use this to lock an owner out of login for up to 15 minutes.
- **Known limit: in Docker, all visitors share one address.** Measured on Docker Desktop, requests from the computer itself and from another container both arrived as `172.17.0.1`, Docker's own gateway. So everybody shares the 50 attempts. The limit per email still works, because it does not use the address. We do not read `X-Forwarded-For`, because anyone can send a fake one and look like a new visitor each time. A real deployment needs its own proxy that sets the address, and the app must trust that header only from that proxy.
- **Bystanders:** the owner's words may still mention other people. Gawah stores no voiceprint, speaker label or profile, but it cannot remove a name the owner said.
- **Backups:** the demo keeps none. In production, erased rows remain in backups until those expire, so retention must be short and erases must be replayed after any restore.
- **Downloaded exports** are outside our control.

## 10. Load (optional)

The assignment gives no marks for load. Do this only after sections 11 and 13 are finished.

These are **targets, not results**. Replace the last column with your own load-test numbers and name the machine.

| Scenario | Target | Measured |
|---|---|---|
| Ingest, batches of 50 | 2,000 events/s, p95 under 250 ms | not yet run |
| Ask, owner with 100,000 events | p95 under 300 ms | not yet run |
| Erase, owner with 100,000 events, under load | under 10 s, other owners unaffected | not yet run |
| 3 times the ingest target | Clean `429`/`503`, no lost acknowledged events | not yet run |

When the database becomes the limit, in this order:

1. Run more app instances behind a load balancer. They hold no state except approximate rate limits.
2. Add PgBouncer in transaction mode. The locks are transaction-scoped, so they still work.
3. Partition owner tables by hash of `user_id`, which already leads every key.
4. Split owners across databases. No owner query spans two owners. Only `entities` is shared, and it can be kept per shard.

Kafka comes after that, if at all, with retention shorter than our erase promise.

## 11. Tests that prove it

A small set on purpose: one test for each loophole or decision in README.md, plus the promises we must never break. Similar cases share one test. `conftest.py` holds the shared setup.

**`test_loopholes.py`**: one test for each loophole in LOOPHOLES.md

- [x] `test_rls_blocks_unfiltered_query`: a query with no user filter returns nothing from others, for every owner table and the audit
- [x] `test_old_buffer_after_erase`: a newly registered device cannot upload pre-erase events
- [x] `test_hostile_input`: every row of the input table in section 14
- [x] `test_log_canary`: no error reply repeats a password or an event, and PostgreSQL runs with the safe log settings
- [x] `test_audit_tamper`: edit, middle delete and tail delete are all reported
- [x] `test_same_erase_twice`: 8 copies of one request write one audit entry

**`test_access.py`**

- [x] `test_tenant_isolation`: every endpoint, tried with the wrong user
- [x] `test_row_security_is_forced_on_every_owner_table`: a new owner table cannot be forgotten
- [x] `test_cannot_save_an_event_for_another_owner`: the database refuses it, whatever the Python code does
- [x] `test_sign_up_stores_only_hashes`: no password or token is stored

**`test_ingestion.py`**

- [x] `test_identical_batches_race`: 20 identical batches at once, sent to two app processes, store one copy
- [x] `test_conflict_keeps_first`: a changed payload does not alter the original
- [x] `test_switch_off_beats_upload`: nothing is stored after "off" is confirmed
- [x] `test_second_device_cannot_bypass_off`: a new device cannot upload words from another device's off period
- [x] `test_replay`: captured batch and switch requests, changed, or replayed now, after 5 minutes, after "off" and after erase

**`test_memory.py`**

- [x] `test_witness_required`: a memory with no source cannot be committed
- [x] `test_repeat_days`: 1, 15 and 30 December repeat, 1, 15 and 31 do not, nor does three times in one day
- [x] `test_sentence_kinds`: which sentences are decisions and intentions, and which only look like one
- [x] `test_question_parts`: the type, dates and words found in a question
- [x] `test_asked_at_limits`: a question from year 0001 or 9999 is refused and does not crash
- [x] `test_answers_have_witnesses`: each question gets exactly the right quotes, or "no support", and no answer text is stored
- [x] `test_late_event`: every arrival order gives identical memories
- [x] `test_last_tuesday`: every row of the time table, plus midnight and offset edges

**`test_erase_export.py`**

- [x] `test_erase_beats_in_flight_upload`: an upload paused before commit, or a registration that started before the erase, is refused, and no row is left
- [x] `test_erase_survives_crash`: killed between the two steps, the worker finishes
- [x] `test_erased_event_stops_citation`: memory, citation and old export all go
- [x] `test_export_cutoff`: an event sent after the start is absent, even if the worker runs later
- [x] `test_audit_is_content_free`: a unique word appears nowhere after erase

**Built but no longer tested**, to keep the set small: two sign-ups with one email, login limits, equal replies for failed logins, refusing words captured while off, the app role's missing permissions, and the `503` when the database is down.

**Checked once by hand**, not by a test: the web page in Chrome, an erase during a real 21 MB download, private words in all container logs after the demo, and a start from a fresh clone.

## 12. The four required decisions

### A. Ordering and removing duplicates

**Chosen:** a unique key on user, device and event ID, with `ON CONFLICT DO NOTHING`. Order is capture time, device, sequence, event ID. First version wins.

| Rejected | The edge case that rules it out |
|---|---|
| Check whether it exists, then insert | Two identical batches both see "not there" |
| Hash of the content as identity | Saying the same sentence twice is two real events, and repeats depend on that |
| Order by sequence number | It restarts after a device reset and means nothing across two devices |
| Order by arrival | An event can arrive days late |
| Last version wins | A resend could silently rewrite evidence that an old answer cites |

**Cost:** a device cannot correct a bad transcript under the same ID. The owner must erase it, and the device must send a new ID.

### B. Is a memory still valid after an erase?

**Chosen:** recompute the affected memories from the remaining events, in the same transaction as the erase. Citations are foreign keys to sources, and answers are not stored as text.

| Rejected | The edge case that rules it out |
|---|---|
| Delete every memory that used the event | A habit seen on 5 days is still true on 4 |
| Keep it if any source remains | A habit on 3 days drops to 2 and is no longer a repeat |
| Clean up later in the background | Until the job runs, answers cite erased words |
| "Deleted" flag on events | The text is still there, and one forgotten filter shows it |
| Store the answer text | The quote survives inside an old answer |

**Cost:** an erase does more work, and old answers can change or lose their evidence.

### C. Leakage through shared entities

**Chosen:** no shared entities. The brief says entities "can be linked", so this is allowed. Nothing is linked between users. Two users who both mention Ravi have nothing in common in the database, and "What did I promise Ravi?" still works, because it searches the owner's own words.

**If we add linking later:** the shared row is a keyed hash with no readable name. Links are private. No ID, count or "shared" flag leaves the server.

| Rejected | The edge case that rules it out |
|---|---|
| Shared row with a readable name | One query mistake shows another user's contact |
| Filter only in Python | One forgotten filter is a leak |
| Plain SHA-256 of the name | Names are easy to guess, so anyone with the table can reverse it |
| Return the shared ID | Two users comparing exports can prove they know the same name |
| Report "entities deleted" after erase | A lower number than expected reveals another user |

**Cost of our choice:** Gawah cannot say that two spellings or two users mean the same person. **Cost of linking:** extra complexity with little product benefit, a key to protect, and a small timing difference.

### D. Erase against ingestion

**Chosen:** revoke first in a short transaction, then delete under an exclusive owner lock. Uploads hold the shared lock and check the epoch again before commit.

| Rejected | The edge case that rules it out |
|---|---|
| Check the device once at the start | The upload passes, erase runs, then the upload commits |
| `SERIALIZABLE` isolation | Correct, but every conflict must be retried, and the reason for a refusal is less clear |
| `FOR SHARE` row lock | Steady uploads can keep an erase waiting |
| `asyncio.Lock` in Python | Fails with two processes |
| Delete in the background | Uploads continue while data is being removed |

**Remaining window:** an upload can commit in the instant between its final check and the erase taking its lock. It is told `stored`, then deleted by that erase. No data survives.

## 13. Loophole review

In the last column, *test* means an automated test checks it on every run, and *by hand* means it was tried once on the finished app.

| # | Question | Attack | Defence | Prototype result | App result |
|---|---|---|---|---|---|
| 1a | Other user's data | Swap IDs in path and body on every endpoint | Forced row-level security, `404` | **Before, policy off: 1 row. After: 0 rows**, write refused | test: before, 1 row. After, 0 rows; `404` on every endpoint |
| 1b | | Cite another user's event | Foreign keys include `user_id` | Refused | not tested again in the app |
| 1c | | Send `userId` or `role` in a body | Unknown fields rejected | not tested | test: `422` |
| 1d | | Reuse a database connection after another user | User setting lasts one transaction | 0 rows | test: 0 rows |
| 2a | Replay | Resend a captured batch | Unique key | 1 copy | test: 20 batches at once, 1 copy |
| 2b | | Read the secret from a captured request and forge a new one | Signed requests | not tested | test: a changed body gets `401` |
| 2c | | Replay "on" after "off" | Version check | not tested | test: `409` |
| 2d | | Resend an event after erasing it | Hash of erased ID | not tested | test: `erased` |
| 2e | | **Erase, register again, upload the old buffer** | Refuse capture before the erase | **Before: stored. After: refused** | test: before, stored. After, refused |
| 3a | Crafted input | **8,100 bytes of Chinese text in an indexed column** | Index the hash, not the text | **Before: database error 54000. After: accepted** | test: before, `503`. After, stored |
| 3b | | SQL in text, IDs and questions | Parameters only, `plainto_tsquery` | not tested | test for text and IDs: stored as plain text, or refused |
| 3c | | HTML in a payload | `textContent`, strict CSP | not tested | by hand in Chrome: shown as text, nothing ran |
| 4a | Logs | **Cause a database error with a transcript in the row** | PostgreSQL log settings | **Before: text in the log. After: absent** | by hand: 2 log lines with the words by default, 0 with our settings. test: the settings are on |
| 4b | | **Send a wrongly typed field containing transcript text** | Own validation error handler | **Before: text in the reply. After: absent** | test: before, the password came back. After, only the field name |
| 4c | | Secret or token in an error or traceback | Fixed error shape, canary test | not tested | by hand: 0 passwords, tokens or keys in the logs |
| 5a | Audit | Edit an entry as database superuser | HMAC chain | Detected at that entry | test: detected |
| 5b | | **Delete the newest entry** | Hash kept outside the database | **Before: not noticed. After: detected** | test: before, not noticed. After, detected, also after later erases |
| 5c | | 20 erases at once | Audit lock | One unbroken chain | not tested |
| 6a | Races | **Send one erase request 8 times together** | Check again under the lock | **Before: 8 audit rows. After: 1** | test: before, 8 entries. After, 1 |
| 6b | | **Start an export during an upload** | Exclusive lock for the cutoff | **Before: 0 rows, later 1. After: 1 and 1** | test: the export waits for the upload and includes it |
| 6c | | Erase during an upload | Section 12 D | Refused, 0 rows left in 15 runs | test: refused, no row left |
| 6d | | Two sign-ups with one email, two exports, two workers on one job | Unique email, one active export, lease token | not tested | test: a second worker takes over and the first is shut out. Two sign-ups at once: not tested |

**Good choices for your two before-and-after fixes:** 2e is easy to explain and breaks a stated promise. 4b is quick to show on video: one request, and the private text comes straight back. 4a is the strongest backup. Commit the failing test first, then the fix, so the history shows both.

## 14. Edge cases

### Input

| Input | Behaviour |
|---|---|
| Empty or whitespace text | `EMPTY_PAYLOAD` |
| 8,192 bytes / 8,193 bytes | Accepted / `PAYLOAD_TOO_LARGE`. Bytes are counted, not characters |
| NUL character or broken Unicode surrogate | `INVALID_TEXT`. PostgreSQL cannot store NUL, and Python crashes when encoding a broken surrogate |
| One character that expands | U+FDFA grows from 3 to 33 bytes when normalised, so only a hash is indexed |
| Invisible or right-to-left control characters | Stored as sent, ignored when matching, isolated on screen |
| `2026-02-30`, second `60`, no offset, offset `+19:00` | `INVALID_TIME` |
| Year before 2000, or over 5 minutes ahead | `TIME_OUT_OF_RANGE` |
| Sequence below 0 or above 2^53 - 1 | `INVALID_SEQUENCE`. Larger numbers lose precision in JavaScript |
| Same event ID twice in one batch | First is `stored`, second is `duplicate` or `conflict` |
| Deep nesting, repeated keys, compressed body | `400`, `400`, `415` |

### Time and memories

| Case | Behaviour |
|---|---|
| Said at 00:30 on Wednesday in India, still Tuesday in UTC | Wednesday. The event's own offset decides |
| Two events at the same instant with different offsets | May count as two local days. Accepted for travellers |
| Same sentence 3 times in one day | Not a repeat |
| Days 1, 15 and 30 / 1, 15 and 31 | Repeat / not a repeat |
| A late event supplies the third day | Repeat appears, with all three sources |
| An erase takes 3 days to 2 | Repeat removed, citations gone |
| "I decided to go", later "I decided not to go" | Both shown, newest first |
| Question with no useful words | Status `NEEDS_DETAIL`: asks for a topic or date, cites nothing |

### Switch, erase and export

| Case | Behaviour |
|---|---|
| New device that never reported | Treated as off |
| Captured while on, sent while off | Refused now, accepted after switching on |
| "Off" arrives during an upload | Upload finishes first or is refused. Nothing is stored after "off" is confirmed |
| Erase with no data | Succeeds and writes an entry with zeros |
| Erase during an export download | Download stops. Bytes already received cannot be recalled |
| Event captured before an export, arriving after it starts | Not included. The snapshot is what the server held |
| Event erased while an export runs | Export restarts without it |

## 15. Trade-offs

| Choice | We gain | We give up |
|---|---|---|
| One PostgreSQL database | Erase, jobs and data in one transaction | One point of failure and a write ceiling |
| Opaque tokens, not JWT | Logout works at once | One database lookup per request |
| Token only in the page's memory | Nothing is saved on the computer, no cross-site request forgery | Every reload means logging in again. An `HttpOnly` cookie would avoid that but needs CSRF protection |
| Derived device secrets | Database leak reveals none | The master key reveals all |
| Signed requests | A captured request cannot be altered | Devices need a roughly correct clock |
| No nonce list | Less state. Batches and "on" are safe to replay | A captured "off" can be replayed for 5 minutes. It only stops capture |
| Off by default | Never records by surprise | One extra step in the demo |
| Refuse capture from off periods | Keeps the promise | Some valid offline events are lost |
| Refuse capture before an erase | Erased words cannot return | Genuine backfill after an erase is impossible |
| First version wins | Evidence never changes | Corrections need a new ID |
| Python, not Java | Less code to build and explain | Lower throughput per process |
| Fixed rules, no language model | Repeatable, explainable, cannot invent | Misses paraphrases and non-English speech |
| Every word must match | Fewer wrong answers | More "no support" replies |
| Account kept after erase | Owner can read the receipt | Email and password hash remain |
| Exports in the database | Erase removes them in one transaction | Larger database |
| Global audit chain | Any edit is visible | Erases wait briefly for each other |

### Decisions taken while building

The plan did not answer these, or answered them differently.

| Question | Decision | Why |
|---|---|---|
| Can a new wearable upload words from before it was registered? | Yes, unless another wearable of the same owner was off at that moment | Otherwise registering a second one bypasses the off switch |
| How do we index long sentences? | Index a 32-byte hash | PostgreSQL limits the size of an index entry, and valid text can be larger |
| How much of the audit chain is kept outside the database? | One line for every entry, not only the newest | With only the newest, a deleted entry could be replaced by the next erase |
| Who may check the whole audit? | A separate container, run by hand | It needs the postgres password, which the app must not have |
| Where does the page keep the login token? | In memory only | Nothing private stays in the browser after a reload |
| What if one kind of background job keeps failing? | Each kind runs and fails on its own | A stuck erase must not stop everybody's memories |
| Do we trust `X-Forwarded-For` for login limits? | No | Anyone can send a fake one |
| Which date phrases do we support? | Only those with one clear meaning. The rest are listed in section 5 | A wrong date gives a wrong memory |
| Should names be linked between users? | No | Little use for owners, and a new way to leak |

**Accepted leaks:** sign-up reveals that an email is registered, because there is no email step. If names were linked, using a name that someone else already used could be faster by a tiny amount. That is one reason we left linking out.

## 16. Weakest parts

Starting points only. Choose three **after** building, from what you actually saw.

1. Keys sit next to the app in the demo. Next: a managed key service.
2. Recall misses paraphrases and Hindi. Next: measure the misses, then add rules with tests.
3. One database node. Next: a synchronous replica and a tested restore that replays erases.
4. Someone holding both the audit key and the outside hash file can rewrite history. Next: send the hash to a separate, write-once system.

## 17. Where the marks are

| Area | Weight | Sections |
|---|---|---|
| Accounts and access control | 20% | 5, 6, 13 (1a to 1d) |
| Switch and ingestion | 15% | 3, 5, 14 |
| Design decisions | 15% | 12, 15 |
| Memories and citations | 15% | 5, 12 B, 14 |
| Loophole review | 15% | 13 |
| Video and README | 15% | 18, and your own README |
| Erase, export and audit | 10% | 5, 12 D |

## 18. Video plan: 9 minutes, limit 10

| Time | Show |
|---|---|
| 0:00 to 1:00 | Fresh clone, one command, page loads (cut the download wait and say so) |
| 1:00 to 3:30 | Sign up, register, switch on, send events, ask, show citations, switch off, show the refusal |
| 3:30 to 5:30 | One loophole: request, bad result, fix |
| 5:30 to 6:30 | Its test failing on the earlier commit, passing now |
| 6:30 to 8:00 | Export and download, erase, device refused, audit check |
| 8:00 to 9:00 | Three weakest parts and what comes next |

## 19. Sources

- Chronis: [home](https://chronis.in/), [how it works](https://chronis.in/how-it-works), [ethics](https://chronis.in/ethics), [locket](https://chronis.in/locket)
- PostgreSQL 18: [explicit locking](https://www.postgresql.org/docs/18/explicit-locking.html), [row security](https://www.postgresql.org/docs/18/ddl-rowsecurity.html), [isolation](https://www.postgresql.org/docs/18/transaction-iso.html), [logging](https://www.postgresql.org/docs/18/runtime-config-logging.html)
- [Python 3.14](https://docs.python.org/3.14/), [FastAPI](https://fastapi.tiangolo.com/), [Pydantic](https://docs.pydantic.dev/), [psycopg 3](https://www.psycopg.org/psycopg3/docs/), [argon2-cffi](https://argon2-cffi.readthedocs.io/)

The ethics page says deletion takes effect within 24 hours and recovery copies are gone within 30 days. This design deletes at once and keeps no backups in the demo.

Open each page before citing it, and add anything else you use.