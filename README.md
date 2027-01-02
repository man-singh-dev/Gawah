# Gawah

> Outline only. Replace every prompt with your own words, then delete this line. DESIGN.md has the facts to check yourself against.

## What it does
<!-- Three or four sentences. Which promise does each main part keep? -->

## Set up from a clean machine
<!-- What must be installed? The one command. How to seed, test and check the audit log. Try it on a fresh clone. -->

## Architecture
<!-- Draw it. Why one app and one database? What happens when each part fails? -->

## Design decisions
<!-- For each: what I chose, what I rejected, which edge case convinced me. -->
### Ordering and duplicates
### Same event ID, different payload
### Payload size limit
### Is a memory still valid after an erase?
### Shared entities without leaks
### Erase against ingestion
### Tokens and passwords
### What "last Tuesday" means
<!-- Define it. Give an example said on a Friday and one said on a Tuesday. -->

Not understood: "this week", "next week", "next month", "on Tuesday" and written dates such as "29 December".

## Loophole review: what broke and how I fixed it
<!-- Fill from your own run. LOOPHOLES.md explains how. Delete any block you did not test, and say so. -->

| # | Loophole | Before | After |
|---|---|---|---|
| 1 | One user could read another user's events | Bilal's query returned 1 of Asha's rows | The same query returns 0 rows |
| 2 | Erased words could come back | The erased words were `stored` again | `CAPTURED_BEFORE_ERASE` |
| 3 | Valid text could crash the database | A valid 8,100-byte sentence got `503` | Stored |
| 4 | An error message repeated private text | The `422` reply contained the password | The reply names only the missing field |
| 5 | The newest audit entry could be deleted unnoticed | The check said nothing was wrong | The check reports the missing entry |
| 6 | One erase request ran eight times | 8 audit entries | 1 audit entry |
| 7 | A second wearable could bypass the off switch | Words from the off period were stored | `CAPTURED_WHILE_OFF` |

### 1. One user could read another user's events

- **What I tested:** A query on `events` with no user filter, run as Bilal while Asha has one event
- **How I found it:** <!-- design review, a failing test, or an accident? -->
- **Why it broke:** <!-- your words -->
- **How I fixed it:** <!-- your words, and the file you changed -->

| | Result from my run | Commit |
|---|---|---|
| Before the fix | `1 failed, 8 passed`: "Bilal's query on events returned 1 of Asha's rows" | `84dab98` |
| After the fix | `9 passed`: 0 of Asha's rows in every owner table | `fd0b727` |

- **Test:** `test_rls_blocks_unfiltered_query`
- **What is still not covered:** <!-- be honest -->

### 2. Erased words could come back

- **What I tested:** Upload an event, erase everything, register a new wearable, and upload the same event from it
- **How I found it:** <!-- design review, a failing test, or an accident? -->
- **Why it broke:** <!-- your words -->
- **How I fixed it:** <!-- your words, and the file you changed -->

| | Result from my run | Commit |
|---|---|---|
| Before the fix | `1 failed`: `{'eventId': 'e-1', 'status': 'stored'}` | `75d1dba` |
| After the fix | `1 passed`: refused with `CAPTURED_BEFORE_ERASE` | `48d825b` |

- **Test:** `test_old_buffer_after_erase`
- **What is still not covered:** <!-- be honest -->

### 3. Valid text could crash the database

- **What I tested:** `POST /v1/events:batch` with one sentence of 2,700 random Chinese characters: 8,100 bytes, under the 8,192 limit
- **How I found it:** <!-- design review, a failing test, or an accident? -->
- **Why it broke:** <!-- your words -->
- **How I fixed it:** <!-- your words, and the file you changed -->

| | Result from my run | Commit |
|---|---|---|
| Before the fix | `1 failed`: status `503` with the code `DATABASE_UNAVAILABLE`, marked as retryable, so a wearable would send it forever | `aac5182` |
| After the fix | `1 passed`: the event is stored | `194feec` |

- **Test:** `test_hostile_input`
- **What is still not covered:** <!-- be honest -->

### 4. An error message repeated private text

- **What I tested:** `POST /v1/signup` with the body `{"password": "CANARY-password"}` and no email
- **How I found it:** <!-- design review, a failing test, or an accident? -->
- **Why it broke:** <!-- your words -->
- **How I fixed it:** <!-- your words, and the file you changed -->

| | Result from my run | Commit |
|---|---|---|
| Before the fix | `1 failed`: the reply contained `"input":{"password":"CANARY-password"}` | `e88380b` |
| After the fix | `1 passed`: the reply has the code `INVALID_REQUEST` and the field name `email`, not the password | `2e11dfb` (also adds login) |

- **Test:** `test_log_canary`
- **What is still not covered:** <!-- be honest -->

### 5. The newest audit entry could be deleted unnoticed

- **What I tested:** Three erases, then `DELETE FROM erase_audit WHERE seq = 3` as the database superuser, then the audit check
- **How I found it:** <!-- design review, a failing test, or an accident? -->
- **Why it broke:** <!-- your words -->
- **How I fixed it:** <!-- your words, and the file you changed -->

| | Result from my run | Commit |
|---|---|---|
| Before the fix | `1 failed`: "not noticed: DELETE FROM erase_audit WHERE seq = 3" | `7d42da1` |
| After the fix | `1 passed`: "entry 3 is missing or was replaced", also after another erase reuses the number | `9a0a2b2` |

- **Test:** `test_audit_tamper`
- **What is still not covered:** <!-- be honest -->

### 6. One erase request ran eight times

- **What I tested:** One `POST /v1/erasures` with the same `requestId`, sent 8 times at once
- **How I found it:** <!-- design review, a failing test, or an accident? -->
- **Why it broke:** <!-- your words -->
- **How I fixed it:** <!-- your words, and the file you changed -->

| | Result from my run | Commit |
|---|---|---|
| Before the fix | `1 failed`: "one request wrote 8 audit entries" | `173089f` |
| After the fix | `1 passed`: 1 audit entry, and all 8 replies show the same receipt | `a43c5e4` |

- **Test:** `test_same_erase_twice`
- **What is still not covered:** <!-- be honest -->

### 7. A second wearable could bypass the off switch

- **What I tested:** Turn the first wearable off, register a second one, and upload words from the off period through it
- **How I found it:** <!-- design review, a failing test, or an accident? -->
- **Why it broke:** <!-- your words -->
- **How I fixed it:** <!-- your words, and the file you changed -->

| | Result from my run | Commit |
|---|---|---|
| Before the fix | `1 failed`: the words from the off period were `stored` | `e52dada` |
| After the fix | `1 passed`: refused with `CAPTURED_WHILE_OFF` | `7d98b54` |

- **Test:** `test_second_device_cannot_bypass_off`
- **What is still not covered:** <!-- be honest -->

### Checked, and did not break
<!-- Attacks that failed the first time count too. For example: swapped IDs, replayed "on", SQL in text. -->

| Attack | Result |
|---|---|
| Bilal uses Asha's IDs on every endpoint | `404`, the same as for something that does not exist |
| A captured "on" request, sent again after "off" | `409 STALE_SWITCH_VERSION` |
| A captured request with one byte changed | `401 INVALID_SIGNATURE` |
| An erased event, sent again | `erased`, not stored |
| SQL as the words of an event | Stored as plain text |
| HTML in an event, opened in Chrome | Shown as plain text, nothing ran |

## Trade-offs and three weakest parts
<!-- What did you actually run into? What would you do next? -->

## Sources and tools
<!-- Pages and documentation used. State any AI tools and what they did. -->