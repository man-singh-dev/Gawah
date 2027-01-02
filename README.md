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
| 1 | One user could read another user's events | | |
| 2 | Erased words could come back | | |
| 3 | Valid text could crash the database | | |
| 4 | An error message repeated private text | The `422` reply contained the password | The reply names only the missing field |
| 5 | The newest audit entry could be deleted unnoticed | | |
| 6 | One erase request ran eight times | | |

### 1. One user could read another user's events

- **What I tested:** <!-- the exact request or command -->
- **How I found it:** <!-- design review, a failing test, or an accident? -->
- **Why it broke:** <!-- your words -->
- **How I fixed it:** <!-- your words, and the file you changed -->

| | Result from my run | Commit |
|---|---|---|
| Before the fix | | |
| After the fix | | |

- **Test:** `test_rls_blocks_unfiltered_query`
- **What is still not covered:** <!-- be honest -->

### 2. Erased words could come back

- **What I tested:** <!-- the exact request or command -->
- **How I found it:** <!-- design review, a failing test, or an accident? -->
- **Why it broke:** <!-- your words -->
- **How I fixed it:** <!-- your words, and the file you changed -->

| | Result from my run | Commit |
|---|---|---|
| Before the fix | | |
| After the fix | | |

- **Test:** `test_old_buffer_after_erase`
- **What is still not covered:** <!-- be honest -->

### 3. Valid text could crash the database

- **What I tested:** <!-- the exact request or command -->
- **How I found it:** <!-- design review, a failing test, or an accident? -->
- **Why it broke:** <!-- your words -->
- **How I fixed it:** <!-- your words, and the file you changed -->

| | Result from my run | Commit |
|---|---|---|
| Before the fix | | |
| After the fix | | |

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

- **What I tested:** <!-- the exact request or command -->
- **How I found it:** <!-- design review, a failing test, or an accident? -->
- **Why it broke:** <!-- your words -->
- **How I fixed it:** <!-- your words, and the file you changed -->

| | Result from my run | Commit |
|---|---|---|
| Before the fix | | |
| After the fix | | |

- **Test:** `test_audit_tamper`
- **What is still not covered:** <!-- be honest -->

### 6. One erase request ran eight times

- **What I tested:** <!-- the exact request or command -->
- **How I found it:** <!-- design review, a failing test, or an accident? -->
- **Why it broke:** <!-- your words -->
- **How I fixed it:** <!-- your words, and the file you changed -->

| | Result from my run | Commit |
|---|---|---|
| Before the fix | | |
| After the fix | | |

- **Test:** `test_same_erase_twice`
- **What is still not covered:** <!-- be honest -->

### Checked, and did not break
<!-- Attacks that failed the first time count too. For example: swapped IDs, replayed "on", SQL in text. -->

| Attack | Result |
|---|---|
| | |

## Trade-offs and three weakest parts
<!-- What did you actually run into? What would you do next? -->

## Sources and tools
<!-- Pages and documentation used. State any AI tools and what they did. -->