# P09 Sign-in (`auth/`): hand-back

Builder: one Claude Opus 5.5 session, 2026-12-05, branch `worktree-agent-ab412855d3cae91b4`
(not pushed; no pull request). Built from `PHASE1-BRIEF.md`, BUILD.md P09,
`package-contracts.md` P09, `contracts/auth.py`, `contracts/ratelimit.py` and
ENGINEERING-STANDARDS S11 to S13.

**Set-up note.** This worktree was first created from an old commit (`c629936`) that had no
`giving/` folder. It had no commits of its own, so its branch was moved forward to the
foundations commit `77ed73f` before any work began. Nothing was rebased or merged, and
nothing outside the worktree was touched.

**Corrections (fix phase, review auth L9; details in `fix-auth.md`).** Three statements
below were wrong when written and are superseded:

- Section 4, "Timing": the outbox delays the *sending*, not the work done in the request,
  so a known email was measurably slower (review H2). Since the fix, `request_link` writes a
  queued request and nothing else, the same statements for any address, and
  `process_sign_in_requests` does the rest (decision 22).
- Section 3, item 2: P02 already offered `blind_index_versioned` and `share_church_keys`;
  reading the version separately raced with rotation (review M5). The fix uses both.
- Not mentioned at all: P09 supplied no re-indexer or re-sealer for `users`, so no church
  with a user could rotate its index key (review H1). The fix supplies them
  (`AuthService.reindexers()`, `resealers()`).
- Section 3, item 3 and every "stepped up after the first code" statement: "code confirmed"
  is now `sessions.code_confirmed_at`; the sign-in code is not a step-up (decision 20).

## 1. What was built

| File | What it is |
|---|---|
| `src/giving/auth/__init__.py` | Exports `AuthService` and `DbRateLimiter`. |
| `src/giving/auth/tokens.py` | 32-byte random tokens (43 URL-safe characters), a shape check, and `sha256`, the only form ever stored. |
| `src/giving/auth/totp.py` | RFC 6238 codes using `pyotp` (30 s steps, 6 digits, ±1 step), "only a step greater than the last one", constant-time comparison, provisioning address naming the church, never the person. Pure. |
| `src/giving/auth/repo.py` | Every SQL statement of the package (D4). Each church query names the church as well as relying on row-level security. Nothing reads the database clock. |
| `src/giving/auth/ratelimit.py` | `DbRateLimiter` (`contracts.ratelimit.RateLimiter`). Fixed windows, and a hit is counted even when it is refused. Church keys are a blind index of `purpose\|value` and global keys are `vault.service_mac(...)`. Each scope is refused in the wrong kind of transaction. It clears its own key's buckets once they are more than two windows old. |
| `src/giving/auth/service.py` | `AuthService` (`contracts.auth.AuthApi`) plus the extensions listed in section 3. |
| `tests/auth/conftest.py` | In-test fakes: AES-GCM `seal`/`open_sealed` bound to church and purpose, a church-keyed `blind_index`, `service_mac`, `GiversApi.find_by_email`, and a recording `enqueue_email`. A `Kit` of sign-in helpers. |
| `tests/auth/test_auth_pure.py` | Tokens, the RFC 6238 test vectors, drift, replay, code and email shape (Hypothesis). |
| `tests/auth/test_auth_links.py` | Links: hashed, expiring, single use (also under concurrency), per-church, the same answer for known and unknown emails, rate limits, opening the page does not use the link, fuzzed tokens. |
| `tests/auth/test_auth_sessions.py` | Sessions: hashed, lifetime, idle limit, sign-out, rotation, church separation, roles read on every request, sign-out everywhere, disabled people, invite, purge. |
| `tests/auth/test_auth_totp.py` | A link alone is never enough (S11), enrolment, a code works once (also under concurrency and at the database update), the confirmation window, the TOTP rate limit, step-up age and renewal (S13), sealed secrets. |
| `tests/auth/test_auth_ratelimit.py` | The limiter, for every church and global purpose. |

### How a sign-in goes

- **Giver.** `request_giver_link` emails a link. Opening the page shows a button and calls
  nothing. Submitting calls `redeem_link`, which gives a giver session.
- **Church user.** `request_user_link`, then `redeem_link`, gives a session that is **no
  principal** until `confirm_totp` accepts a code on it, within 15 minutes of the link being
  used. An `invited` user first calls `enrol_totp` (I1 finds their id with
  `pending_user_for`). Their first accepted code makes them `active`.
- **Step-up.** `confirm_totp(..., step_up=True)` sets `stepped_up_at`.
  `Principal.stepped_up` is true for 10 minutes after it.

## 2. What was not built, and why

- **Recovering a lost authenticator.** `enrol_totp` refuses a user who is already `active`
  (`Conflict`): otherwise whoever holds the email could replace a working authenticator. A
  reset needs an officer-driven function (for example, set the user back to `invited`; the
  stored step may stay where it is). The contract has no such function, so this needs a
  decision.
- **Passkeys.** D16 says later.
- **The web pages and the cookie.** These are I1's (section 7).
- **The per-address limit on redeeming links** (`SIGN_IN_ATTEMPT_PER_ADDRESS`). See
  contract problem 6.

## 3. Contract problems

1. **There is no way to create or disable a user**, although P09 is the only writer of
   `users`. I added `AuthService.invite_user(conn, *, email, name, vault, at) -> UserId` and
   `disable_user(conn, user_id, *, at) -> int` (the second also revokes every session). The
   caller must have `MANAGE_USERS` allowed and write the audit entry. They should go into
   `AuthApi`.
2. **`BlindIndexFunction` does not return its key version**, but
   `users.email_bidx_key_version` is required. P09 reads the newest unretired `index`
   version from `tenant_keys` (P02's table, read only). If no index key exists, it raises
   `Conflict`. This can race with key rotation. P02 should expose the version, or the
   contract should return `(index, version)`.
3. **`sessions` has no "code confirmed" column.** P09 treats `stepped_up_at IS NOT NULL` as
   "confirmed". The first accepted code on a session always sets it, whatever `step_up`
   says, because it *is* a freshly confirmed code. Later codes set it only with
   `step_up=True`. This matches the definition of `stepped_up`, but the docstring "step_up
   also sets stepped_up_at" reads more narrowly than this.
4. **I1 cannot learn the user of a session that has not confirmed a code**
   (`principal_for` returns `None`), yet it must call `enrol_totp(user_id)`. I added
   `pending_user_for(conn, token, *, at) -> UserId | None`.
5. **`redeem_link` cannot retire the browser's old session.** I added an optional keyword
   `previous_token`, which is revoked in the same transaction. The new token on every
   sign-in is the rotation itself.
6. **`redeem_link` takes no client address, and a failed redemption raises, which rolls
   back the caller's transaction.** So P09 cannot count `SIGN_IN_ATTEMPT_PER_ADDRESS` there.
   I1 must call `RateLimiter.hit(..., SIGN_IN_ATTEMPT_PER_ADDRESS, address)` in its own
   transaction, which commits, before calling `redeem_link`. Tokens are 256-bit, so guessing
   is not practical anyway. `confirm_totp` returns `False` instead of raising, so its
   `TOTP_PER_USER` count does commit.
7. **The functions take only `conn`.** The church is read with `select app_tenant_id()`, the
   schema's own read-only function. Nothing sets it, and the db-boundary scan passes. The
   integrator should confirm this use is acceptable. `principal_for` also refuses a
   `tenant_id` argument that differs from the transaction's church.
8. **The sealed format of `users.identity_sealed` is not fixed.** P09 seals the JSON
   `{"name": ..., "email": ...}` with purpose `user.identity`, the same shape as givers'.
   P11 must open it that way.
9. **`purge_expired(conn, *, at)`** is a further small extension. It deletes expired links
   and sessions that ended more than a day earlier, for a periodic job.

## 4. Assumptions other packages must share

- **I1:** the link page's GET must never call `redeem_link`; only the POST does. The cookie
  `giving_session` holds `NewSession.token`. The church comes from the address. If
  `principal_for` returns `None`, the person is signed out. Every `STEP_UP_REQUIRED` action
  is re-checked by `authz.decide` through `Principal.stepped_up`; the code form calls
  `confirm_totp(step_up=True)`. For `request_*_link`, I1 shows the same page whatever the
  outcome. Only `InvalidInput` (a badly shaped address) can differ, and it depends only on
  the text typed.
- **Timing:** a known email does more work (one insert and one queued email). I1 should not
  let response time reveal this, for example by answering the same way and sending through
  the outbox later, as it already does.
- **P11:** sign-in emails carry `{"login_token_id", "token"}`. P11 builds the address from
  the church and the token, and overwrites `params_sealed` once the email is sent.
  Recipients are `Recipient(GIVER, giver_id)` or `Recipient(USER, user_id)`.
- **P02:** `find_by_email` and `blind_index` normalize with `normalize_for_index`. Rate-limit
  church keys are `blind_index("<purpose>|<value>", purpose=RATE_LIMIT)`.
- **P10:** `user_roles` never holds `giver`. Roles are read on every request, so granting or
  removing a role takes effect on the next request.
- Only `active` givers and non-`disabled` users get links. Only `active` givers and
  `active` users get principals.

## 5. Proofs (each protection removed in a scratch copy; the named test then fails)

Script: `remove.py` in the session scratchpad. For each case it copies `giving/`, makes one
textual change, and runs the named test.

| Protection removed | Test that failed |
|---|---|
| Link stored as the raw token, not its hash | `test_a_known_giver_gets_one_link_and_its_token_is_stored_only_hashed` |
| `used_at is null` not checked | `test_a_link_gives_a_giver_session_once` |
| Link expiry not checked | `test_an_expired_link_fails` |
| Unknown giver email raises instead of returning | `test_the_answer_is_the_same_for_a_known_and_an_unknown_email` |
| Rate limit counted only for known emails | same |
| Link requests not rate-limited | `test_links_are_limited_per_email_and_per_address_and_the_answer_never_changes` |
| Disabled giver still sent a link | `test_a_disabled_or_erased_giver_gets_no_link_and_an_old_link_stops_working` |
| Erased giver's old link still redeemable | same |
| Disabled user's link still redeemable | `test_a_disabled_user_loses_every_session_and_cannot_sign_in` |
| Session expiry not checked | `test_a_giver_session_lasts_its_lifetime_and_no_longer` |
| Revoked session still accepted | `test_sign_out_ends_the_session_and_only_that_one` |
| No idle limit for users | `test_a_user_session_left_idle_ends` |
| Old session not retired at sign-in | `test_each_sign_in_makes_a_new_session_and_retires_the_browsers_old_one` |
| Disabled giver keeps their session | `test_a_giver_who_is_disabled_loses_their_session_at_once` |
| Disabled user keeps their session | `test_a_disabled_user_with_a_live_session_row_is_still_refused` |
| `disable_user` does not revoke | `test_a_disabled_user_loses_every_session_and_cannot_sign_in` (first attempt: still passed; strengthened in `a56487b`, now fails) |
| Sign-out everywhere across churches | `test_sign_out_everywhere_refuses_another_churchs_principal_and_non_people` |
| User session usable without a code (S11) | `test_a_link_alone_is_not_enough_even_for_an_enrolled_active_user` (added in `a56487b` after the first attempt still passed) |
| `match_step` does not skip used steps | `test_a_step_at_or_before_the_last_accepted_one_never_matches` |
| SQL "greater step only" removed | `test_the_database_update_accepts_only_a_greater_step` (added in `a56487b`) |
| Accepted step never stored | `test_a_code_works_once` |
| Drift widened to 2 steps | `test_the_previous_and_next_step_are_accepted_and_no_further` |
| No time limit between link and first code | `test_a_code_must_come_soon_after_the_link` |
| Codes not rate-limited | `test_codes_are_rate_limited_per_user_even_when_right` |
| TOTP secret stored unsealed | `test_the_first_code_enrols_the_user_and_makes_the_session_usable` |
| A working authenticator replaceable | `test_a_working_authenticator_cannot_be_replaced_through_enrolment` |
| Step-up lasts 10 times too long | `test_step_up_lasts_its_time_and_a_new_code_renews_it` |
| Step-up renewed without `step_up` | same |
| Rate-limit key is the raw value | `test_a_church_limit_allows_exactly_its_hits_per_window` |
| Church limit allowed outside a church | `test_each_scope_is_refused_in_the_wrong_kind_of_transaction` |
| Global limit allowed in a church transaction | same |
| Refused hits not counted | `test_a_church_limit_allows_exactly_its_hits_per_window` |

**One protection no test can show on its own:** the `principal_for` check that its
`tenant_id` argument equals the transaction's church. With it removed,
`test_a_session_of_one_church_is_nothing_at_another` still passes, because each query also
filters on the church and row-level security hides the other church's rows anyway. Church
separation for these tables rests on row-level security, which Phase 0's separation tests
prove. The explicit filters and this check are a second and third layer, kept on purpose.

## 6. Check results

`bash scripts/check.sh` (local PostgreSQL 16 started by the suite, Python 3.13.18):

```
== ruff check            All checks passed!
== ruff format --check   149 files already formatted
== mypy --strict src     Success: no issues found in 52 source files
== bandit -q -r src      (no output)
== pip-audit             No known vulnerabilities found
== pytest --cov          908 passed; TOTAL 2453 statements, 0 missed, 426 branches, 0 partial: 100%
== core/ and db/         TOTAL 351, 0 missed, 84 branches: 100%
All checks passed.
```

`src/giving/auth/*`: 406 statements, 108 branches, 100% line and branch. 107 tests in
`tests/auth/`. No `pragma: no cover` in the package. No new dependency (`pyotp` was already
allowed by D6).

## 7. For the integrator

```python
from giving.auth import AuthService, DbRateLimiter
from giving.vault import seal, open_sealed, blind_index  # P02
from giving.notify import enqueue_email  # P11

limiter = DbRateLimiter(blind_index=blind_index)
auth = AuthService(
    givers=givers_api,
    enqueue_email=enqueue_email,
    seal=seal,
    open_sealed=open_sealed,
    blind_index=blind_index,
    rate_limiter=limiter,
)
```

- Call every method inside `tenant_tx(pool, church_id)` for the church in the address. A
  `service_tx` raises `InvalidInput`. Global rate limits need a `service_tx`.
- Use the database clock nowhere. Pass `at=clock.now()`.
- The church's `index` data key must exist before `invite_user` (P02 creates it).
- Schedule `purge_expired` once a day per church.
- Set the cookie `HttpOnly; Secure; SameSite=Lax; Path=/<church slug>` with `Max-Age` from
  `NewSession.expires_at`. Revoke on sign-out with `sign_out`.
- The two extensions I1 needs (`pending_user_for`, `previous_token`) and the three P09
  needs (`invite_user`, `disable_user`, `purge_expired`) are on `AuthService`, not on the
  `AuthApi` Protocol. Type against `AuthService` until the contract adds them.

Tests: `pytest tests/auth -q` (about 6 seconds).
