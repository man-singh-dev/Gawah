# Loophole workbook: how it broke, how I fixed it

Six loopholes, one for each question in section 5 of the assignment.

**About the results below:** they come from a small prototype on PostgreSQL 16, not from your app. Use them to know what to expect. In your README, write only what **your** run shows.

## How to record each one

1. Write the test. Build the version without the fix, and run it.
2. **It must fail.** Save the output or a screenshot, then commit: `test: show <problem>`.
3. Add the fix and run the same test. Save the passing output, then commit: `fix: <problem>`.
4. Put both commit IDs in the README.

To show the failure again later, without changing your current work:

```bash
git worktree add ../before <failing-commit-id>
cd ../before && docker compose -p before run --rm test pytest tests/<file>.py -k <test_name>
```

Stop your main app first if both use the same port. Run this only on your own machine.

**Be exact about how you found each one.** If you left a fix out to show the failure, say "I built it without this check first to prove the check was needed." Do not say you found it by accident.

## 1. One user could read another user's events

*Assignment question 1: other users' data*

- **Attack:** A query that forgets its user filter, run as Bilal, while Asha has one event.
- **Version that breaks:** Turn row-level security off for `events` in the first commit.

| | Prototype result |
|---|---|
| Before | Bilal's query returned **1** of Asha's rows |
| After | The same query returned **0** rows |

- **Why it broke:** The filter lived only in application code, so one mistake was enough.
- **Fix:** `ENABLE` and `FORCE ROW LEVEL SECURITY`, with a policy that compares `user_id` to the signed-in user.
- **Test:** `test_rls_blocks_unfiltered_query`
- **Be ready to answer:** Why does the app connect as a role that does not own the tables?

## 2. Erased words could come back

*Assignment question 2: replay*

- **Attack:** Store an event, erase everything, register a new device, then send the same event again from the new device.
- **Version that breaks:** Leave out the check against the last erase time.

| | Prototype result |
|---|---|
| Before | Result was `stored` |
| After | Result was `CAPTURED_BEFORE_ERASE` |

- **Why it broke:** Duplicates are detected per device. A new device has a new ID, so the old event looked new.
- **Fix:** Save the time of the last erase for each owner. Refuse any event captured at or before it.
- **Test:** `test_old_buffer_after_erase`
- **Be ready to answer:** What real data does this rule lose?

## 3. Valid text could crash the database

*Assignment question 3: crafted input*

- **Attack:** Send one sentence of 2,700 random Chinese characters: 8,100 bytes, under the 8,192 limit.
- **Version that breaks:** Put an ordinary index on the normalised sentence.

| | Prototype result |
|---|---|
| Before | PostgreSQL error `54000`, which reaches the user as a `500` |
| After | The row was saved |

- **Why it broke:** PostgreSQL limits how large one index entry can be. The payload limit allowed more than that.
- **Fix:** Index a SHA-256 hash of the sentence, which is always 32 bytes.
- **Test:** `test_hostile_input`
- **Be ready to answer:** Why did an English sentence of the same length not prove the code was safe?

## 4. An error message repeated private text

*Assignment question 4: secrets and transcripts in errors*

- **Attack:** Send an event whose `text` is an object, such as `{"x": "CANARY"}`, instead of a string.
- **Version that breaks:** Use FastAPI's default validation reply.

| | Prototype result |
|---|---|
| Before | The `422` reply contained `CANARY` |
| After | The reply held only `INVALID_REQUEST` and the field name `text` |

- **Why it broke:** FastAPI includes the rejected input in its error to help developers.
- **Fix:** A custom handler for `RequestValidationError` that returns field names only.
- **Test:** `test_log_canary`
- **Be ready to answer:** Where else could the same text leak? (Look at the PostgreSQL log.)

## 5. The newest audit entry could be deleted unnoticed

*Assignment question 5: audit tampering*

- **Attack:** As the database superuser, delete the last row of `erase_audit`, then run the audit check.
- **Version that breaks:** Check only that each entry links to the one before it.

| | Prototype result |
|---|---|
| Before | The check said **ok** |
| After | The check said **tail missing** |

- **Why it broke:** The remaining entries still link correctly. Nothing inside the database says another one existed.
- **Fix:** Write the latest hash to a file outside the database, and compare it during the check.
- **Test:** `test_audit_tamper`
- **Be ready to answer:** What can someone do if they control both the database and that file?

## 6. One erase request ran eight times

*Assignment question 6: race condition*

- **Attack:** Send the same erase request, with the same `requestId`, 8 times at once.
- **Version that breaks:** Take the lock, but do not check again whether the request is already done.

| | Prototype result |
|---|---|
| Before | **8** audit entries |
| After | **1** audit entry |

- **Why it broke:** The lock made them wait their turn. Each one still ran when its turn came.
- **Fix:** After getting the lock, read the request's status again and stop if it is done.
- **Test:** `test_same_erase_twice`
- **Be ready to answer:** Why is a lock alone not enough?

## Which to show on video

Use **number 4**. It takes about 90 seconds and is easy to follow:

1. Send the bad request to the old version. Point at `CANARY` in the reply.
2. Say what it means: "This could have been someone's private conversation."
3. Show the few lines that changed.
4. Send the same request to the new version.
5. Run the test on the old commit, where it fails, and on the new one, where it passes.

**Number 2** is the best second choice, because it breaks the promise that owners can erase their data.

If time is short, finish 2 and 4 completely. The assignment asks for at least two fixes with before-and-after tests, but the review must still cover all six questions.