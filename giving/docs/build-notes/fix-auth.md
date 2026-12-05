# P09 Sign-in (`auth/`): fix-phase hand-back

Builder: one Claude Opus 5.5 fix session, branch `worktree-agent-a15f03a1d4c202f98` (reset to
`9433a1f`, the foundations hand-back; not pushed, no pull request, nothing merged or
rebased). Inputs: `fix-phase-brief-per-package.md` (P09 section), `DECISIONS-AFTER-REVIEW.md`
(items 16, 20 to 25), `reviews/auth.md`, `fix-foundations.md`, `package-contracts.md`,
`contract-gaps.md` (5, 9, 39 to 44), ENGINEERING-STANDARDS 3.3.

Changed only `src/giving/auth/`, `tests/auth/` and the build notes `auth.md` (corrections,
review L9) and this file.

## 1. What changed, in short

- `request_link` (decision 22) counts both rate limits, takes the church's key lock in shared
  mode, computes the email's versioned blind index and writes one `sign_in_requests` row:
  **the same statements whether or not anyone has the address**, nothing else.
  `process_sign_in_requests` (every minute, under `LockName.SIGN_IN_QUEUE`, try-lock, released
  explicitly in `finally`) answers each queued request in its own savepoint: finds the giver
  or user by the index, makes the link and queues its email if they may sign in, marks it
  processed. A failing request is counted in `stuck_items`, set aside after
  `SET_ASIDE_AFTER_TRIES` with one `ITEM_SET_ASIDE` alert, and never blocks the rest. A
  request older than `SIGN_IN_REQUEST_LIFETIME` is dropped unanswered.
- `confirm_totp -> NewSession | None` (decisions 20, 21): every accepted code **replaces the
  session** (old row revoked, new token, `code_confirmed_at` now, the old session's end);
  `stepped_up_at` is set only with `step_up=True` and carried over by a plain code. A wrong
  code (or a replayed one) is counted in `users.totp_failures` and audited
  (`sign_in.code_refused`); the fifth in a row locks the user for `TOTP_LOCKOUT`
  (`totp_locked_until`, `sign_in.locked`, `SIGN_IN_LOCKED` alert); a right code clears the
  count; while locked every code is refused before the secret is opened.
- `principal_for` needs `code_confirmed_at`, counts roles with `effective_at <= at` (D16).
- `enrol_totp(session_token)`, `redeem_link(expect=, previous_token=)` (the purpose is checked
  in the `UPDATE`, so a link submitted on the wrong page is not used up),
  `invite_user` (shared key lock + versioned index), `disable_user -> None`,
  `reset_authenticator` (D23), `purge_expired` (links, sessions, requests, church rate
  buckets), `reindexers()` / `resealers()` (D24), sign-out everywhere / disable / reset also
  use up unused links.
- New: `auth/rotation.py` (`UserEmailReindexer`, `SignInRequestReindexer`,
  `UserColumnResealer`, all compare and swap); `DbRateLimiter.purge`;
  `AuthService.link_allowed_across_churches` (L5); `client_address_key` (IPv6 /64).
- `AuthService` keeps the wiring's six arguments and adds optional `audit`,
  `blind_index_versioned`, `share_church_keys`, `stuck`, `vault` (defaults: P10's
  `AuditWriter(seal=seal)`, P02's functions, `giving.db.stuck.stuck_items`, none). A
  `TYPE_CHECKING` function makes mypy prove `AuthService` is an `AuthApi`.
- Tests: the old in-test fakes of P02 and P11 are gone. Every sign-in test now runs on
  `tests/fixtures/real_stack.py` (real vault, sealing, `Givers`, `Outbox`, `AuditWriter`,
  `role_grant`); a test reads a link from the outbox row's sealed parameters as the email
  would carry it. 178 tests in `tests/auth/` (was 111), one strict xfail (section 4).

Commits: `4ffbf94` (the fix and the move to the real stack), `4c36e09` (removal gaps closed,
two redundant protections dropped, `auth.md` corrected), and this note.

## 2. The work list

Severity from `reviews/auth.md`. Tests are in `tests/auth/`.

| Item | Status | Where / test |
|---|---|---|
| H1 HIGH no reindexer/resealer | FIXED (`4ffbf94`, `4c36e09`) | `test_auth_rotation.py`: `test_a_church_with_users_rotates_its_index_key_and_everyone_still_signs_in`, `test_without_p09s_reindexers_the_rotation_is_refused`, `test_a_new_seal_key_reaches_every_users_sealed_column`, `test_a_value_that_does_not_open_is_skipped_and_the_rest_resealed`, both compare-and-swap tests, `test_the_reindexer_refuses_an_index_made_under_another_version`. The `sign_in_requests` reindexer **deletes** old-version rows (see shared problem 7). |
| H2 HIGH timing reveals a known email | FIXED (`4ffbf94`) | `test_auth_links.py::test_a_known_and_an_unknown_email_run_exactly_the_same_statements` (records every statement on both paths, giver and user), `test_asking_writes_one_request_and_nothing_else_known_or_not`; queue: `test_auth_queue.py` |
| M1 MED no lockout | FIXED | `test_auth_totp.py::test_five_wrong_codes_in_a_row_lock_the_user_and_tell_the_officers`, `test_a_right_code_starts_the_count_again`, `test_only_one_of_two_requests_reaching_the_limit_locks`, `test_two_requests_with_the_same_code_at_once_succeed_only_once` (the loser counts) |
| M2 MED no rotation at confirmation | FIXED | `test_confirming_a_code_replaces_the_session_token`, `test_one_session_confirmed_twice_at_once_is_replaced_once` |
| M3 MED `enrol_totp(user_id)` | FIXED | `test_enrolment_is_only_for_the_pending_sessions_own_invited_user` |
| M4 MED per-user limit unproved | FIXED | `test_codes_are_rate_limited_per_user_across_sessions_even_when_right` (two sessions; removal 24) |
| M5 MED index without the key lock | FIXED | `test_auth_rotation.py::test_storing_an_index_waits_for_a_key_rotation_in_progress[invite/request]`, version check in the rotation test |
| M6 MED `stepped_up_at` as confirmed | FIXED | `test_the_first_code_enrols_the_user_and_makes_the_session_usable` (not stepped up), `test_step_up_needs_its_own_code_and_lasts_its_time`, `test_a_link_alone_is_not_enough_even_for_an_enrolled_active_user` |
| L1 sign-out everywhere kills links | FIXED (also disable, reset) | `test_sign_out_everywhere_also_ends_unused_links`, `test_a_disabled_user_loses_every_session_and_link_and_cannot_sign_in` |
| L2 purge buckets and requests; IPv6 /64 | FIXED | `test_old_links_sessions_requests_and_buckets_are_purged`, `test_auth_ratelimit.py::test_purge_*`, `test_ipv6_addresses_are_limited_by_their_64`, `test_a_client_address_that_is_not_one_is_refused` |
| L3 `redeem_link(expect=)` | FIXED | `test_a_link_is_good_only_for_its_own_purpose` |
| L4 / D23 `reset_authenticator` | FIXED for a lost authenticator | `test_auth_reset.py` (all). Re-enabling a **disabled** user is NOT done: `reset_authenticator` refuses a disabled user (`Conflict`); bringing a disabled person back needs a decision (Fable). |
| L5 per-email limit across churches | FIXED in P09; I1 must call it | `AuthService.link_allowed_across_churches` (a `service_tx`, before `request_link`); `test_a_link_across_churches_is_limited_per_email`. Not on `AuthApi` (shared problem 5). |
| L6 I1 token in the URL path | NOT FIXED: I1's (no `/sign-in/` paths in logs, `Referrer-Policy: no-referrer`, token by POST) | |
| L7 untested protections | FIXED: R2, R4, R9, R10, R12 each have a test (removals 26, 25, 28, 29, 30). R1 (church filter in `use_login_token`) is defence in depth: row-level security holds it and the tenancy tests prove that; removal 63 survives by design. | |
| L8 GET does not redeem | NOT FIXED: I1/I2 (an HTTP test). P09's half stays: `test_opening_the_links_page_does_not_use_it`. | |
| L9 hand-back statements wrong | FIXED | `auth.md` "Corrections" paragraph |
| Gap 9 `AuthApi` lacked members | FIXED: everything on the contract is implemented; mypy checks `AuthService` against `AuthApi` (`service.py`, `_implements_the_contract`) | |
| Gap 41 | superseded by `code_confirmed_at` | |
| Gap 44 / D23 | FIXED (above) | |
| D25 / gap 5 cookie path | Nothing to build in P09: `SESSION_COOKIE_PATH` is a contract constant; I1 sets the cookie (`Path=/c/<slug>`) | |
| D16 roles effective at `at` | FIXED | `test_a_role_counts_only_from_when_it_takes_effect`, `test_auth_reset.py::test_an_officer_role_not_yet_in_effect_does_not_count` |
| D20, D21, D22, D24 | FIXED (M2/M6, M1, H2, H1) | |
| Gap 39 (`blind_index_versioned`) | used, through an adapter (shared problem 1) | `test_p02s_versioned_index_is_taken_in_either_order` |
| Gap 40 | P09's part FIXED (H1) | |
| Gap 42 (per-address limit on redemption) | I1's, unchanged | |
| Gap 43 (identity shape) | unchanged: P09 seals `{"name","email"}`; the reindexer reads `email` (`rotation.email_of`) | |
| Marker `auth/repo.py` (`mark_stepped_up`) | REMOVED (function gone; `insert_confirmed_session`, `revoke_session_by_id`) | |
| Marker `auth/service.py` (class) | REMOVED | |
| Marker `vault/rotation.py:70` | Supplied (`SignInRequestReindexer`); the marker is in P02's file, which I may not edit: the integrator removes it and corrects its wording ("marks ... processed": it deletes, shared problem 7) | |
| Neighbours for real (P02, P11, P10) | DONE: the whole `tests/auth/` kit is on `real_stack` | |

Choices worth knowing (inside the decisions, not against them):

- Every accepted code replaces the session, also a plain code on a confirmed session (the
  contract names the first code and step-up; one rule is simpler for I1: always set the
  returned cookie).
- A replayed code counts as a wrong code. A lock clears the count, so after it ends five
  more wrong codes are needed for the next lock (decision 21's "five in a row").
- While locked, the rate-limit hit is still counted, but no failure is counted and nothing is
  audited per refused code.
- Audit entries written by sign-in itself (`sign_in.*`) name a `SYSTEM` actor labelled
  `sign-in`, subject `user:<id>`. `user.authenticator_reset` names the officer or operator.
- Alert `day` is the UTC date of `at`.
- The operator may reset **only** a church's only active officer; every other reset is by
  another active officer holding a fresh step-up (D-3 "with step-up"), checked against the
  database, not the principal's claimed roles.

## 3. Proofs by removal (R7)

Each protection was removed by one textual change in a scratch copy of `giving/`, the named
test run, and the file restored (runner in the session scratchpad, `fix-auth/mut.py`). 63
removals; **61 caught**, 2 survive by design.

| # | Protection removed | Caught by |
|---|---|---|
| 1-2 | `request_link` does extra work for a known email / looks the person up | `test_a_known_and_an_unknown_email_run_exactly_the_same_statements` |
| 3-4 | per-request isolation / the savepoint in the queue (R2) | `test_a_request_that_keeps_failing_is_set_aside_and_alerted_and_never_blocks` |
| 5-6 | set-aside alert (R1) / marking the request set aside | same |
| 7-8 | explicit unlock / the try-lock check | `test_one_worker_at_a_time_and_the_lock_is_released_by_the_worker` |
| 9-10 | stale request dropped / future request left queued | `test_a_stale_request_is_dropped_and_never_acted_on`, `test_a_request_from_the_future_waits` |
| 11-12 | old session revoked on confirmation / revocation conditional | `test_confirming_a_code_replaces_the_session_token`, `test_one_session_confirmed_twice_at_once_is_replaced_once` |
| 13-15 | sign-in code is not step-up / plain code carries step-up / principal needs `code_confirmed_at` | `test_the_first_code_enrols...`, `test_step_up_needs_its_own_code...`, `test_a_link_alone_is_not_enough_even_for_an_enrolled_active_user` |
| 16-20 | lock made / lock enforced / lock ends exactly on time / wrong code audited / lock alerted | `test_five_wrong_codes_in_a_row_lock_the_user_and_tell_the_officers` |
| 21-22 | right code resets the count / one locker | `test_a_right_code_starts_the_count_again`, `test_only_one_of_two_requests_reaching_the_limit_locks` |
| 23 | enrolment only through a pending session (M3) | `test_enrolment_is_only_for_the_pending_sessions_own_invited_user` |
| 24 | TOTP limit per user, not per session (review R6, M4) | `test_codes_are_rate_limited_per_user_across_sessions_even_when_right` |
| 25 | `status <> 'disabled'` in the step update (review R4) | `test_the_step_update_refuses_a_disabled_user` |
| 26 | `created_at <= at` in `use_login_token` (review R2) | `test_a_link_is_not_usable_before_it_was_made` |
| 27 | link purpose (L3) | `test_a_link_is_good_only_for_its_own_purpose` |
| 28 | `created_at <= at` in `live_session` (review R9) | `test_a_session_is_nothing_before_it_was_made` |
| 29 | per-address hit counted when the email is full (review R10) | `test_the_per_address_limit_is_counted_even_when_the_email_limit_is_full` |
| 30 | only an `active` user is a principal (review R12) | `test_only_an_active_user_is_a_principal` |
| 31 | sign-out everywhere ends links (L1) | `test_sign_out_everywhere_also_ends_unused_links` |
| 32-33 | purge of rate buckets / of requests (L2) | `test_old_links_sessions_requests_and_buckets_are_purged` |
| 34 | IPv6 by /64 (L2) | `test_ipv6_addresses_are_limited_by_their_64` |
| 35 | `DbRateLimiter.purge` scope check | `test_purge_needs_a_church_or_service_transaction` |
| 36 | normalization across churches (L5) | `test_a_link_across_churches_is_limited_per_email` |
| 37-39 | shared key lock in `invite_user` / `request_link`; stored version (M5) | `test_storing_an_index_waits_for_a_key_rotation_in_progress`, the rotation test |
| 40-42 | users reindexer / requests reindexer / version check (H1) | rotation tests |
| 43-44 | compare and swap in the resealer / the reindexer | the two "changed while" tests |
| 45-47 | a bad value is skipped / batch limit honoured / skipping continues | `test_a_value_that_does_not_open_is_skipped_and_the_rest_resealed` |
| 49-58 | reset: sessions ended / not oneself / an officer / fresh code / operator only for the only officer / same church / audited / officers alerted / disabled refused / vault needed | `test_auth_reset.py` |
| 59-60 | roles from `effective_at` (D16) in `principal_for` / in the officer check | `test_a_role_counts_only_from_when_it_takes_effect`, `test_an_officer_role_not_yet_in_effect_does_not_count` |
| 61-62 | disabled user's link refused / disable uses up links | `test_a_link_of_a_user_disabled_since_it_was_sent_signs_nobody_in`, `test_a_disabled_user_loses_every_session_and_link_and_cannot_sign_in` |

Survived, by design:

- **48**, a code that lost the race in the conditional step `UPDATE` is counted as a failure:
  the per-user rate-limit bucket row already serializes two code checks of one user, so the
  second always reads the advanced step and is refused (and counted) by `match_step`; the
  conditional `UPDATE` is the last line (proved at the repository level by
  `test_the_database_update_accepts_only_a_greater_step`).
- **63**, the church filter in `use_login_token` (review R1): row-level security holds it.

Two protections were **deleted** as redundant after their removals survived: `request_link`'s
own `normalize_for_index` (both the church limit's key and the email index are blind
indexes, which normalize; still tested by `test_the_per_email_limit_counts_every_spelling_of_one_address`
and `test_the_address_is_matched_whatever_its_case`), and the resealer's inner limit check
(a page never holds more than the limit).

## 4. Shared problems (not edited; for the integrator and the named owner)

1. **`blind_index_versioned` order disagrees.** `contracts.vault.BlindIndexVersionedFunction`
   returns `(index, version)`; P02's `vault.sealing.blind_index_versioned` returns
   `(version, index)`. P09 calls it through `_vault_blind_index_versioned`, which takes either
   order by type, so it keeps working whichever way P02 settles it. Owner: P02 (match the
   contract), then the adapter can go.
2. **`AuthApi.reset_authenticator` has no `vault`**, but it must write an audit entry and
   queue emails, both of which seal. P09 takes an optional `vault=` keyword (or
   `AuthService(vault=)`) and raises `InvalidInput` before any change without one. Owner:
   contracts (add `vault: KeyVault`), wiring (pass it).
3. **`GiversApi` cannot find a giver by email index.** The queue keeps only the index
   (decision 22), so P09 reads `givers.id` by `email_bidx` itself (read only), then calls
   `GiversApi.get_giver` for the status. Owner: contracts/P02 (`find_by_email_index`) or
   `package-contracts.md` (list the read).
4. **The wiring passes no `audit`** (`package-contracts.md`, `tests/fixtures/real_stack.py`).
   P09 then builds its own `AuditWriter(seal=seal)`, which writes the same chain; the wiring
   should pass the shared instance (`audit=audit`) and `vault=vault`.
5. **L5 needs a `service_tx`**, which `request_link` (a church's `tenant_tx`) cannot be.
   `AuthService.link_allowed_across_churches` is not on `AuthApi`; I1 calls it (or
   `RateLimiter.hit(SIGN_IN_LINK_PER_EMAIL_ALL_CHURCHES, normalize_for_index(email))`) in a
   committed `service_tx` before `request_link`. Owner: contracts.
6. **`rate_buckets_global` is never purged by a church job.** `DbRateLimiter.purge(conn,
   at=)` in a `service_tx` does it; the jobs table should list it daily. Owner: I1.
7. **`sign_in_requests` re-indexing deletes, not "marks processed".** `rotate_index_key`
   refuses if any row, processed or not, still names an old version, and `giving_app` may
   update only `status` and `processed_at`; so old-version rows are deleted (the person asks
   again). The marker comment at `vault/rotation.py:70` says otherwise. Owner: integrator.
8. **No contact-address fallback yet in P11** (decision 27). When the operator resets a
   church's only officer, the church has no active officer and the `OPERATOR_ACCESS_NOTICE`
   and `AUTHENTICATOR_RESET` alert queue nothing today.
   `test_auth_reset.py::test_the_operators_reset_is_noticed_at_the_churchs_contact_address`
   is `xfail(strict=True, reason="needs notify fix")`. Owner: P11; integrator removes the mark.
9. **`ready_church` makes its officer with `fake_sealed()` identity**
   (`tests/fixtures/real_stack.py`). The real `Outbox` cannot open it, so any officer alert in
   a `ready_church` fails, and P09's reindexer (rightly) stops an index rotation there. Now
   that `invite_user` exists, `ready_church` should use it. P09's tests build their own church
   through P01 and P02 for this reason. Owner: foundations/integrator.
10. **Set-up:** `pip install --require-hashes -r requirements-dev.txt` alone leaves out the
    runtime packages (`psycopg` and others); `requirements.txt` is needed too.
11. **`db/bootstrap.py:38`** (create a missing role) is covered only on a fresh cluster; a
    reused cluster reports 99.98%. Environment only.

## 5. What other packages must now know

- **I1.** `request_link(kind=)` replaces `request_giver_link`/`request_user_link`; run
  `process_sign_in_requests` every minute per church (its own transaction; it returns 0 if
  another worker holds the queue). Commit after `confirm_totp` returns `None`. **Set the
  cookie from the `NewSession` that `confirm_totp` returns** (every accepted code, sign-in or
  step-up, replaces the token). `enrol_totp` takes the pending cookie. `redeem_link(expect=)`
  with the page's kind. Client addresses may be passed raw or as `address_key(...)`; anything
  that is not an address is `InvalidInput`. Call `link_allowed_across_churches` first (5).
  Daily: `purge_expired` per church and `DbRateLimiter.purge` in a `service_tx`. Pass
  `vault=` to `reset_authenticator` after `decide(MANAGE_USERS)`.
- **P11.** New officer alerts from P09: `SIGN_IN_LOCKED` and `AUTHENTICATOR_RESET` (subject:
  the user id), `ITEM_SET_ASIDE` (subject: the sign-in request id); and
  `OPERATOR_ACCESS_NOTICE` `{"audit_seq"}` to `OFFICERS`. Their templates are P11's.
- **P02.** Rotation commands pass `auth.reindexers()` and `auth.resealers()` with P02's own.
  Both P09 resealers are compare and swap and skip a value that does not open.
- **P10.** Actions written: `sign_in.code_refused {failures}`, `sign_in.locked {until,
  failures}`, `sign_in.code_confirmed {}`, `user.authenticator_reset {by_operator}`.

## 6. Check results

`bash scripts/check.sh` on a fresh PostgreSQL 16 cluster (port 55509, data directory
`/tmp/fix-auth-pg`), at `4c36e09`: ruff, ruff format (352 files), mypy --strict (117
files), bandit, pip-audit (no known vulnerabilities): clean. **3444 passed, 1 xfailed**
(the strict xfail in section 4, item 8), 0 failed; coverage **100% line and branch** (9653
statements, 2282 branches); core/ and db/ alone 100%. `giving.auth` alone: 680 statements,
168 branches, 100%. "All checks passed."
