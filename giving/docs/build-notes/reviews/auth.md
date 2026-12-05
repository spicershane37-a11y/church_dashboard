# Review: P09 Sign-in (`auth/`)

Reviewer: adversarial review session, 2026-12-05, on the merged tree (branch
`claude/inspiring-gates-79ar6p`). Code: `giving/src/giving/auth/`. Hand-back:
`giving/docs/build-notes/auth.md`. Experiments ran in a scratch copy against a throwaway
PostgreSQL 16 on port 55409 (the data directory was `/tmp/giving-review-auth-55409`, because the
`postgres` user cannot traverse `/tmp/claude-0`). The cluster has since been stopped and removed.
Experiment file (scratch only): `tests/auth/test_review_exp.py`. Removal script: `tools/remove.py`.

Counts: BLOCKER 0, HIGH 2, MEDIUM 6, LOW 9.

## Findings

| ID | Sev | What | Evidence | Fix | D/S |
|---|---|---|---|---|---|
| H1 | HIGH | **P09 supplies no `Reindexer` for `users.email_bidx` and no `Resealer` for `users.identity_sealed` / `users.totp_secret_sealed`.** P09 is the only writer of `users`. As a result, any church with even one church user can never rotate its index key: `rotate_index_key` raises `Conflict`. Re-sealing never reaches the users' columns, so an old seal key can never be retired. Together these break S6 ("rotation is built in from the first day") for every real church. The hand-back does not mention it. | `vault/rotation.py:63-66` lists `users.email_bidx_key_version` in `INDEXED_COLUMNS`. `grep Reindexer\|Resealer src/giving` finds only `givers/rotation.py`. P02's own test `tests/integration/vault/test_vault_rotation.py::test_an_index_rotation_refuses_to_leave_any_row_unfindable` passes on this tree and shows the Conflict with one user present. | Add `auth/rotation.py` with `USER_REINDEXERS` and `USER_RESEALERS`, modelled on `givers/rotation.py`. The reindexer opens `identity_sealed`, reads the email and recomputes the index under the new version. Use compare and swap, and take `lock_church_keys`. Export them for I1's rotation command. | Demonstrated |
| H2 | HIGH | **Response timing shows whether an email is known** (S12; BUILD P09 says "same reply whether or not the email is known"). For a known email, `request_giver_link` / `request_user_link` also do an `insert into login_tokens` plus the whole of `enqueue_email`. In the real P11 that means opening the identity, sealing the recipient and the parameters, and inserting into the outbox, all inside the request. The hand-back's remedy ("sending through the outbox later, as it already does") is wrong: the outbox delays the *sending*, not this work. Knowing that an address is a giver at church X reveals that the person gives there. | E1: with the test fakes (no sealing, no outbox insert), the median over 80 tries each was **known 2.014 ms against unknown 1.270 ms**. The real P11 adds more. `service.py:126-137`, `146-160`, `175-212`. | On the unknown path, do the same work (insert a decoy `login_tokens` row that is never sent, or seal a dummy value). Better, move the whole lookup and link creation out of the request: queue a job keyed by the email's blind index and answer immediately. As a minimum, have I1 pad responses to a fixed time. Add a test that compares the statements and seal calls made on the two paths. | Demonstrated (P09 layer), suspected larger once wired |
| M1 | MED | **No lockout, back-off, alert or record for wrong TOTP codes.** The limit is 5 per 15 minutes per user, for ever. An attacker who holds the officer's mailbox can make about 20 guesses an hour, each with roughly a 3 in 1,000,000 chance. That is about a 50% chance in roughly 16 months, and nobody is told. Nothing is audited. | E2: 60 wrong codes over 3 hours across 12 link sessions, then the right code was still accepted. Nothing was recorded. | Add an escalating lockout per user, for example a daily cap that then needs an officer to reset it. Email the user and the officers after N failures. Write an audit entry (a code only) for each failed and each successful sign-in. | Demonstrated |
| M2 | MED | **The session token is not rotated when the code is confirmed.** The token issued by `redeem_link` while the session is still pending becomes, unchanged, a full officer session that is also stepped up. This is session fixation, because an officer's privilege changes at `confirm_totp` and not at `redeem_link`. The chain: an attacker who obtains the officer's link redeems it, plants the pending cookie in the officer's browser (by cookie injection or login CSRF), and the officer types their own code. The attacker then holds a stepped-up session. | E3. `service.py:327-331` writes `stepped_up_at` on the same row and token. | Have `confirm_totp` (on the first code, and preferably on every step-up) revoke the row and return a new `NewSession`. This changes the contract (it now returns `bool`); until then, document I1's duty. | Demonstrated (no rotation); exploit suspected |
| M3 | MED | **`enrol_totp(user_id)` is not tied to a session.** Any caller that has an invited user's id gets a fresh secret back, and the user's earlier secret is overwritten. The only binding is I1's promise to pass `pending_user_for(token)`. | E4. `service.py:262-282`. | Have it take `session_token`, resolve the user with `pending_user_for` inside, and refuse anything else. | Demonstrated (API); exploit depends on I1 |
| M4 | MED | **The per-user TOTP limit is not proven.** Keying the limit per session (which lets an attacker multiply guesses by opening more sessions) passes all 107 tests. | Removal R6 below. | In `test_codes_are_rate_limited_per_user_even_when_right`, spread the tries over two link sessions. | Demonstrated |
| M5 | MED | **`invite_user` and `request_user_link` compute and store or look up a blind index without holding P02's shared key lock (`vault.keys.share_church_keys`).** `invite_user` also reads the key version (`repo.current_index_key_version`) separately from `blind_index`. A rotation that commits between those two reads stores an index under one key with the other key's version. Contract problem 2 says P02 should expose the version, but `vault.sealing.blind_index_versioned` already exists. | `service.py:419-423`, `repo.py:54-60`. P02 takes the lock in `givers/api.py:174`. | Call `share_church_keys` and then `blind_index_versioned`, or add both to the contract. Becomes live once H1 is fixed. | Suspected |
| M6 | MED | **`stepped_up_at` is overloaded as "code confirmed".** (a) The sign-in code is itself a 10-minute step-up: `confirm_totp(step_up=False)` at sign-in gives `stepped_up=True`. Email plus one code therefore reaches LOOK_UP_GIVER, MANAGE_PROCESSOR and MANAGE_USERS with no second prompt. S13 says "confirm again"; the contract docstring says "step_up=True also sets stepped_up_at". (b) Any future writer that sets `stepped_up_at`, such as a passkey step-up, would turn a session that never passed TOTP into a principal. | E8. `service.py:301`, `327-328`, `354`. | Add a `confirmed_at` column in migration 0002. Set `stepped_up_at` only with `step_up=True`, or decide explicitly (Fable) that the sign-in code counts as step-up and fix the contract text. | Demonstrated |
| L1 | LOW | `sign_out_everywhere` leaves unused sign-in links live. A link issued before "sign out everywhere", for example after a suspected compromise, still signs in for up to 15 minutes. | E5. `repo.py:319-341`. | Also set `used_at` on that subject's unused `login_tokens`. | Demonstrated |
| L2 | LOW | `rate_buckets` rows keyed on attacker-chosen values are never purged. Clean-up happens only when the same key is hit again, and `purge_expired` does not touch the table. Keying on the full address lets an attacker with an IPv6 /64 evade the per-address limit. | E6: 100 rows were still there 3 days later, after `purge_expired`. `ratelimit.py:56-72`. | Delete `window_start < at - 2 h` in `purge_expired`, or in a scheduled job. I1 should key IPv6 addresses by /64. | Demonstrated |
| L3 | LOW | Links are not bound to purpose at redemption. `redeem_link` takes no expected purpose, so a user link submitted on the giver page gives a user session. | E7. `service.py:214-258`. | Add `expect: SubjectKind` and raise `NotFound` on a mismatch. | Demonstrated |
| L4 | LOW | A disabled user can never come back. Nothing re-enables a user, `invite_user` with the same email raises `Conflict`, and there is no way to reset a lost authenticator (the builder admits this). | E9. `repo.py:103-119`. | Add `reset_user(user_id)` (officer-driven, step-up required, audited) that sets the user to `invited` and clears the secret. | Demonstrated |
| L5 | LOW | No email-bombing limit across churches. The per-email limit is per church only, so one address can be sent 5 links an hour by every church. | `contracts/ratelimit.py:171`. | Add a global per-email limit in a `service_tx` (I1). | Suspected |
| L6 | LOW | The sign-in token sits in the URL path (`/sign-in/<kind>/<token>`, P11 `notify/deps.py:75`), so access logs and Referer headers can capture it (S10). | | I1: do not log `/sign-in/` paths, send `Referrer-Policy: no-referrer`, and accept the token by POST from the page. | Suspected |
| L7 | LOW | Several protections are untested; removing each one still passes everything: the `created_at <= at` guards (R2, R9), `status <> 'disabled'` in `advance_totp_step` (R4, the guard for a race with `disable_user`), the per-address limit still being counted when the per-email limit is full (R10), and `principal_for` accepting only `active` (R12). | Removal table. | Add a targeted test for each. | Demonstrated |
| L8 | LOW | `test_opening_the_links_page_does_not_use_it` proves only that three other P09 functions do not consume a link. That the GET handler calls nothing is I1's property and is untested here. | `test_auth_links.py:167-183` | I1/I2: an HTTP test in which a GET on the link page leaves `used_at` null. | — |
| L9 | LOW | Two statements in the hand-back are wrong. The remedy in section 4 ("Timing") is wrong (see H2). Contract problem 2 overlooks the existing `blind_index_versioned` and `share_church_keys` (see M5). H1 is not mentioned. | | Correct the hand-back. | — |

## BUILD.md P09, line by line

| Must do / test | Status | Where |
|---|---|---|
| Links hashed at rest | Done | `tokens.py:35`, `service.py:186-196` |
| Short-lived (15 min) | Done | `repo.py:216-222`, `test_an_expired_link_fails` |
| Bound to purpose | Partly: stored, but not checked at redemption (L3) | `repo.py:225-227` |
| Same reply, known or unknown | Partly: same return value and errors, different timing (H2) | `service.py:119-160` |
| Rate-limited | Done for requests. Redemption is left to I1 (contract problem 6, acceptable). | `service.py:162-173` |
| Sessions hashed, expiring, revocable | Done | `repo.py:240-341` |
| Rotated at sign-in | Partly: at link redemption, not at code confirmation (M2) | `service.py:239-252` |
| TOTP enrolment and checking, always | Done, except recovery (L4) and the binding of enrolment (M3) | `service.py:262-331` |
| Step-up | Done, with the conflation in M6 | `service.py:327-366` |
| Sign-out everywhere | Done, except links (L1) | `service.py:391-403` |
| Test: used link fails | Done | `test_a_link_gives_a_giver_session_once` |
| Test: expired link fails | Done | `test_an_expired_link_fails` |
| Test: church A link fails at B | Done (row-level security plus a filter; the filter alone is not proven, R1) | `test_a_link_for_one_church_fails_at_another` |
| Test: opening the page does not use the link | Partly (L8) | |
| S11 (a link is never enough) | Done | `test_a_link_alone_is_not_enough_even_for_an_enrolled_active_user` |
| S12 | Partly (H2, M1) | |
| S13 | Done, with M6 | |

## Removal experiments (mine; scratch copy, `tools/remove.py`)

| # | Protection removed | Test run | Result |
|---|---|---|---|
| R1 | Church filter in `use_login_token` (row-level security left in place) | `test_a_link_for_one_church_fails_at_another` | **Still passes** (defence in depth; the row-level security tests cover it) |
| R2 | `created_at <= at` in `use_login_token` | all of `tests/auth` | **Still passes** |
| R3 | 15-minute window between link and first code | `test_a_code_must_come_soon_after_the_link` | Fails (good) |
| R4 | `status <> 'disabled'` in `advance_totp_step` | all of `tests/auth` | **Still passes** |
| R5 | Idle check in `confirm_totp` | `test_a_code_on_an_idle_session_is_refused` | Fails (good) |
| R6 | TOTP limit keyed per session instead of per user | all of `tests/auth` | **Still passes** |
| R7 | TOTP limit removed | `test_codes_are_rate_limited_per_user_even_when_right` | Fails (good) |
| R8 | Disabled user still sent a link | all of `tests/auth` | Fails (good) |
| R9 | `created_at <= at` in `live_session` | all of `tests/auth` | **Still passes** |
| R10 | Per-address hit skipped once the per-email limit is full | all of `tests/auth` | **Still passes** |
| R11 | `stepped_up_at` set on every accepted code | all of `tests/auth` | Fails (good) |
| R12 | `principal_for` accepts `invited` users | all of `tests/auth` | **Still passes** (unreachable today, because the first code activates the user) |

Other test checks: there are no assertion-free tests, and `pytest.raises` is used with specific
types. The tests use in-test fakes for P02 and P11 (`tests/auth/conftest.py`), so the real
`blind_index` key lookup and the real `enqueue_email` (ownership check, dedupe) are not
exercised with P09. I2 must cover that. Coverage of `giving.auth` is 100% line and branch
(verified: 406 statements, 108 branches).

## Contract work-arounds

1. `invite_user` / `disable_user` / `purge_expired` / `pending_user_for` / `previous_token`
   are reasonable, but they live only on `AuthService`. I1 must type against `AuthService`.
   `enrol_totp` should take a token (M3).
2. Index version read separately: unsafe under rotation (M5).
3. `stepped_up_at` as "confirmed": safe today because P09 is its only writer; fragile (M6).
4. The church comes from `select app_tenant_id()`: safe. It reads the schema's own function,
   and `principal_for` cross-checks it against its argument.
5. `SIGN_IN_ATTEMPT_PER_ADDRESS` left to I1: acceptable given 256-bit tokens, but I1 must call
   it in a transaction that commits before `redeem_link`.
6. A wrong TOTP code returns `False` so that its rate-limit hit commits. This **depends on I1
   committing the transaction when `confirm_totp` returns False**. If I1 raises or rolls back
   on a failed code, the TOTP limit counts nothing.

## For the integrator

P09 needs from others:
- **P02/vault:** an index key before `invite_user`; `share_church_keys` and
  `blind_index_versioned` on the contract (M5); rotation wired with P09's reindexer and
  resealers once they exist (H1).
- **P11:** sign-in params `{"login_token_id","token"}`, overwritten after sending;
  `USER_SIGN_IN_LINK` only for invited or active users (already so in `outbox.py:225`).
- **I1:**
  - Call everything in `tenant_tx` for the church named in the address.
  - Commit after `confirm_totp` returns False.
  - Count `SIGN_IN_ATTEMPT_PER_ADDRESS` in a committed transaction before `redeem_link`.
  - Never call `redeem_link` on GET.
  - Pass `previous_token`.
  - Call `enrol_totp` only with `pending_user_for(cookie)`.
  - Cookie: `HttpOnly; Secure; SameSite=Lax; Path=/<slug>`.
  - Add CSRF protection on the redeem POST (login CSRF).
  - Send `Referrer-Policy: no-referrer` and keep `/sign-in/` paths out of logs.
  - Use a constant response time on link requests (H2).
  - Key IPv6 rate limits by /64.
  - Run a daily `purge_expired` and a `rate_buckets` sweep.
- **P10:** `user_roles` never holds `giver`. Audit entries for invite and disable are the
  caller's.

Others need from P09: `USER_REINDEXERS` / `USER_RESEALERS` (H1); a reset path for a user (L4).

## What held up

- Tokens: 256-bit `secrets`, shape-checked before any query, only SHA-256 stored.
- Single use under concurrency: the conditional `UPDATE … used_at is null RETURNING`, proven
  by a lock-wait test.
- Expiry is checked at the boundary.
- Church binding: an explicit filter plus row-level security, and `principal_for`
  cross-checks the church.
- TOTP replay: the per-user "greater step" rule in Python, in the SQL `WHERE` and in the
  trigger, with a concurrency test. The drift window is exactly ±1 and comparison is
  constant-time.
- A failed redemption always gives the same `NotFound`.
- Disabled and erased people lose sessions and links.
- Roles are read on every request.
- `NewSession.__repr__` hides the token.
- Error messages carry no PII.
- No SQL is built from strings.
