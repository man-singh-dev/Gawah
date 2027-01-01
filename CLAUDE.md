# Build instructions for Gawah

DESIGN.md is the specification. Read all of it and `core-guarantees.sql` before writing code. If the two disagree, or a rule cannot be built as written, stop and ask. Do not quietly change behaviour.

## Rules that must not be broken

1. Every owner transaction: set `app.user_id`, take the owner lock as its own statement, then read. Isolation is `READ COMMITTED`.
2. Lock order is owner, device, derive, entities, audit. Sort rows before inserting.
3. The app connects as the `app` role, never as the table owner. Use `SECURITY DEFINER` functions only for login, token and device lookup, job claiming, entity cleanup and the audit head. Sign-up does not need one: the app role may insert `id`, `email` and `password_hash` into `users`, but never read, change or delete a user.
4. The cutoff sequence uses `CACHE 1` and is read only while holding the owner lock.
5. Recompute memories by changing only the sources that differ. Never delete and recreate them.
6. Never log payloads, questions, names, tokens, secrets or raw SQL errors.
7. Never acknowledge an event before its transaction commits.
8. No LLM, Kafka, Redis, ORM or frontend framework.
9. Render user text with `textContent`, never `innerHTML`.
10. Never return internal row numbers, shared entity IDs, the export cutoff or the audit sequence.
11. Every owner write compares the erase epoch under the lock.
12. Verify the device signature before parsing the JSON body.
13. Apply the PostgreSQL log settings from DESIGN.md section 9 in Docker Compose and the test database.
14. Apply every row of "Python and FastAPI traps" in DESIGN.md section 2.
15. Build SQL with parameters only. Never use f-strings or `%` formatting for SQL.
16. Every owner transaction uses `async with conn.transaction()`. Never hold a connection while hashing a password or building a reply.
17. Compare signatures with `hmac.compare_digest`. Create tokens with `secrets`.
18. Pass the current time in as an argument. Time phrases take an anchor date and never read a clock.

## Layout

Python 3.14, FastAPI, `psycopg` 3, `argon2-cffi`, `pytest`. Pin exact versions in a lock file. Use type hints everywhere and check them with `mypy --strict`.

```
gawah/
  fence.py        owner, device, derive and audit locks. The only file that takes advisory locks
  db.py           pool, owner transaction, migration runner
  security.py     passwords, tokens, request signatures
  errors.py       one error shape, validation handler
  body.py         the only place that reads and parses request bodies
  rules/          text, time and memory rules. Pure functions: no FastAPI, no database
  features/       account, device, capture, recall, export, erase, audit
  worker.py       memories, exports, unfinished erases
  seed.py
migrations/       numbered .sql files
web/              plain HTML, CSS, JavaScript
tests/
```

## Build order

Finish each step, run its tests, and show the output before starting the next.

1. Docker Compose, SQL migrations, roles, `fence.py`, health check, and loophole 1 with `test_rls_blocks_unfiltered_query`
2. Accounts, tokens, `test_tenant_isolation` (starts here, when endpoints exist), extended with each new endpoint, and loophole 4 with `test_log_canary`: a sign-up with no email must not repeat the password
3. Devices, signed requests and switch
4. Ingestion: duplicates, conflicts, limits. Extend `test_log_canary` to event text
5. Time parser and memory rules as pure functions, then the derive worker
6. Recall and citations
7. Erase one event, then erase everything, including crash recovery
8. Export
9. Web client
10. Audit chain check, loophole tests, log canary
11. Seed command and one-command start from a clean clone
12. Load tests, only if everything above is done

If time runs short, cut load tests, secret rotation, the memory list page and shared entity linking. Never cut isolation, erase or citation tests.

## Tests

- Use only `test_loopholes.py`, `test_access.py`, `test_ingestion.py`, `test_memory.py`, `test_erase_export.py`, and `conftest.py` for shared setup.
- Write a test only if it proves a requirement, a loophole fix or a race condition. Do not test simple helpers, getters or framework behaviour.
- Keep the set small: only tests for a loophole or decision shown in README.md, or for something on the never-remove list below. Use one parametrised test for similar cases. DESIGN.md section 11 is the list.
- Keep test names the same, because LOOPHOLES.md and README.md use them. List any test to remove and why, then wait for the author's approval.
- Never remove tests for cross-user access, the six loopholes, duplicate batches, switch off, erase against upload, erased citations, the export cutoff or audit content.
- Run tests against PostgreSQL 18 in Docker Compose. Never SQLite or a mocked database.
- Connect as the `app` role in tests too, or row-level security is not being tested.
- Control races with `asyncio.Event` at named points, not `sleep`. Run at least one race test against two app processes.
- For erase tests, put a unique word in every field, then search every table for it.
- Write the race test first and watch it fail before adding the lock.
- Tick a DESIGN.md box only after that test passes. Write load numbers only from a real run.

## Code style

The repository should read as the work of a person who used AI as a helper.

- Write comments the way you would explain the code to a teammate: short, plain, and about why. Skip comments that only repeat the code.
- Give types, classes, functions and variables plain names that say what they hold, such as `Owner` or `asha_rows`. Avoid names like `DataManagerImpl`, `obj` or `tmp2`. Keep the names already fixed in DESIGN.md and `core-guarantees.sql`.
- No extra spaces or blank lines. Use them only where Python or readability needs them.
- Never hide or deny the use of AI. README.md says which tools were used.

## Working with the author

The author must be able to defend every line in an interview.

- Before each step, explain the plan in plain words and wait for agreement.
- After each step, ask the author three questions about the code. Do not move on until they can answer.
- The author makes every commit. Never run `git commit`, `git push` or any other command that changes Git history.
- At each commit point, stop and give the author: the files that changed and why, in simple words; the test output; the exact `git add` command, naming each file; and a short suggested commit message. Do not start the next part until the author says "committed".
- A failing test and its fix are separate commit points. Never rewrite, backdate or invent history.
- Do not write README.md, the loophole findings or the "first approach was wrong" note. Those are the author's own words.
- Never report a test as run unless it was run.
- For each loophole in LOOPHOLES.md: first prepare the version without the fix plus its failing test, show the author the failure, and stop. The author saves the output and commits it. Prepare the fix only after they say "committed", then stop again so they can commit it separately.