# Fix-phase foundations: hand-back

Builder: the shared-foundations session, 2026-12-06, on `claude/inspiring-gates-79ar6p` (main
checkout; not pushed, no pull request). Inputs: `DECISIONS-AFTER-REVIEW.md` (binding),
`contract-gaps.md`, the eleven reviews, BUILD.md, ENGINEERING-STANDARDS 3-4, phase 0 notes.
The per-package work list is `fix-phase-brief-per-package.md`.

## 1. Result of the checks

`bash scripts/check.sh` at the end: ruff, ruff format, mypy --strict (116 files), bandit,
pip-audit (no known vulnerabilities): clean. **3369 tests passed**, 0 failed; coverage
**100% line and branch** (9379 statements, 2222 branches); core/ and db/ alone 100%. At the
start the suite had 10 failures (the church-number clash); 3248 passed after the first commit.

Commits: `fa1cb24` (counter), `cbe7594` (contracts, migration 0002, fixtures, minimal package
changes, tests), `5c1b808` (brief, FIX-PHASE markers), `86323d8` (ADRs, BUILD.md, package
contracts, Stripe list), and this note.

## 2. What changed

### Shared test support (`tests/fixtures/`)

- `factories.next_church_number()`: the one counter for `test-church-NNN`; the tenancy tests
  use it; `tests/security/test_fixtures_look_fake.py` refuses any function that formats such a
  slug without calling it.
- `factories.grant_role_row`, `append_audit_row`, `prepare_for_activation` (keys and an active
  officer, as migration 0002 requires); `populate_church` fills every new table.
- `strict.py`: `StrictAudit` (enforces the registry, `canonical_json`, the actor's church, an
  aware time) and `allowed_decision` (a minted, bound decision). The tenancy-admin and notify
  tests now use the real `authz.decide`; tests that built `Decision(ALLOW)` by hand use
  `allowed_decision`.
- `real_stack.py`: `build_real_stack(pool, clock)` wires every package as the wiring map says,
  on `FakeProviderRegistry`; `ready_church(stack)` makes an active church through the real
  packages. Pytest fixture `real_stack` in `tests/conftest.py`. `tests/integration/
  test_real_stack.py` proves X1 and X2 of contract-gaps are gone (settings-screen and
  key-opened entries accepted by the real writer).

### Contracts (`src/giving/contracts/`)

- `audit.py`: `AUDIT_ACTIONS`, the one registry (35 actions, every one written today plus those
  the fix phase needs), each with its keys and writer. `audit/actions.py` derives from it.
- `authz.py`: `Decision` bound to church, actor, action, resource with a proof only
  `mint_decision` makes (a `dataclasses.replace` to another resource is refused);
  `require_decision_for`; actions `VIEW_DEPOSIT_LINES`, `SETTLE_UNKNOWN`,
  `ACKNOWLEDGE_DEPOSIT_LINE`; `POLICY_FLOOR`; `STEWARD_GRANT_DELAY`; `ChurchPolicy` immutable and
  strict `from_json`; `RolesApi` (`roles_of(..., at=)`, `pending_grants`); `Period`,
  `TotalsCell`, `TotalsView`, `BreakdownCell`, `TotalsApi` (the snapshot design and its proof);
  `DepositFundRow`, `DepositView`, `DepositsApi`.
- `ledger.py`: `PaymentFacts.succeeded_at`, `amount_cents` (required); `get_attempt`,
  `latest_attempt`, `settle_unknown`, `list_adjustments`, `breakdown`,
  `unsettled_gifts_in_year`; `at` on `set_checkout_ref`, `set_next_attempt`;
  `record_unmatched_payment -> UnmatchedPaymentId | None`; every rule in the docstrings.
- `provider.py`: `ObjectGone`, `CursorExpired`; `MoneyRoute`, `ALL_MONEY_ROUTES`,
  `Capabilities.refused_routes` (safe only when all refused); `CheckoutResult.method_ready`;
  `PaymentState.succeeded_at`; `DisputeStatus.INQUIRY`, `PREVENTED`, `DisputeState.
  funds_withdrawn`; `PayoutLineCategory.REFUND_FAILURE`, `RESERVE`, `PAYOUT_REVERSAL`;
  `LOOKUP_SLACK` (48 h); `Resolution.NEVER_CONFIRMED` replaces `NOT_SENT`;
  `fetch_payment_method`; `WebhookVerifier`, `ProviderFactory.verifier_for_account`,
  `accounts_to_visit`; `ProviderAccountsApi.add_account(webhook_secret=None)`,
  `set_webhook_secret`, `reprobe`.
- `fake_provider.py`: scenarios `BANK_FAILS_BEFORE_SUCCESS`, `SERVER_ERROR`,
  `SUCCEEDS_THEN_INQUIRY`; `Fault` (failing checkout creation, partial lookup, fetch failures,
  object gone, revoked key, expired cursor, unverified bank); `FAKE_BEHAVES_LIKE_STRIPE`;
  controls `inject`, `emit_objectless_event`, `fail_payout`, `add_reserve`.
- `scheduler.py`: `MAX_DAYS_LATE`, `RETRY_EXPIRES_AFTER`; `LockName` gains `TENANT_STATUS`,
  `VAULT_KEYS`, `USER_ROLES`, `CHECKOUT`, `RATE_CHECK`, `STATEMENT`, `TOTALS_SNAPSHOT`,
  `SIGN_IN_QUEUE`, `CUSTOMER`; `ADVISORY_UNLOCK`, `ADVISORY_XACT_LOCK`, `lock_text_for_ref`;
  `SchedulerApi.set_setup_checkout`, `change_schedule`, `record_failure`; `run_day` only today;
  `ScheduleChange` moved here.
- `tenancy.py`: `ACTIVATION_ACTION`, `FirstChurchKeys`, `tenant_by_id`, `churches_for_jobs`,
  `PermissionDenied` in the errors.
- `auth.py`: `request_link`, `process_sign_in_requests`, `redeem_link(expect,
  previous_token)`, `pending_user_for`, `enrol_totp(session_token)`, `confirm_totp ->
  NewSession | None`, `invite_user`, `disable_user`, `reset_authenticator`, `purge_expired`,
  `reindexers`, `resealers`; `TOTP_FAILURES_BEFORE_LOCK`, `TOTP_LOCKOUT`,
  `SESSION_COOKIE_PATH`.
- `vault.py`: `BlindIndexVersionedFunction`, `EnsureChurchKeys`, `Resealer`, `Reindexer` (with
  the CAS-or-lock rule).
- `givers.py`: `payment_method_by_ref`; `read_identity` via `require_decision_for`; erase and
  save rules.
- `email.py`: `GIFT_NOT_CONFIRMED`, `GIFT_SKIPPED`, `STATEMENT_RESEND`, `AUDIT_DIGEST`; ten
  alert codes; officers fall back to the contact address; `SlugLookup`; `StatementsApi`;
  `dedupe_key_for` canonicalises ids (review notify N8, fixed here).
- `reconcile.py`: `RATE_CHECK_MIN_CENTS`, `DepositLine`, `record_rate_applied`,
  `acknowledge_line`, `deposit_lines`; matching rules in `pull_payouts`.
- `webhooks.py`: `EVENT_SET_ASIDE_AFTER_TRIES`, verify-first order; `states.py`:
  `ProviderEventOutcome.SKIPPED`, `SignInRequestStatus`, `StuckItemStatus`.
- `ratelimit.py`: `WEBHOOK_PER_CHURCH`, `WEBHOOK_PER_ADDRESS`, `RETURN_PAGE_PER_ADDRESS`,
  `SIGN_IN_LINK_PER_EMAIL_ALL_CHURCHES`, `address_key` (IPv6 by /64).
- `reasons.py`: `OUTCOME_NEVER_CONFIRMED`, `RETRY_EXPIRED`, `GIFT_CANCELLED`,
  `METHOD_KIND_DIFFERS`, `LineAcknowledgement`; `KEPT_AS_NEW_GIFT` removed (D36).
- `settings.py`: fee-rate limits (D10); the daily ceiling's meaning.
- `checkout.py`: `start(tenant_id, ...)` in two transactions; `expire_abandoned(tenant_id, ...)`
  per row; `complete_from_return -> ReturnOutcome`; `GiftRequest.shown_text_sha256`;
  `authorization_text_for_change`, `record_change_authorization`.
- `stuck.py` (new): `StuckKind`, `SET_ASIDE_AFTER_TRIES`, `StuckItemsApi`; implemented in
  `giving.db.stuck` (the shared writer).

### Schema (`migrations/0002_after_review.sql`)

`sessions.code_confirmed_at` (a step-up needs it); `users.totp_failures`,
`totp_locked_until`; `sign_in_requests`; `audit_log.recorded_at` and `append_audit` (church
from the transaction, refuses a backdate of more than 5 minutes); `user_roles.effective_at`
(steward a day later), `role_grant`, `role_remove` (audit in the same statement; steward only
from another active officer; never the last active officer); INSERT/UPDATE/DELETE on
`user_roles` and `audit_log` revoked from `giving_app`; `add_first_church_keys`;
`church_ready_to_activate`; `set_tenant_status` replaced (church scope pending <-> active
only; active needs account, profile, both keys, an active officer); fee-rate and entered-rate
CHECKs; `tenant_keys_guard` (versions in order, retired once and never the newest, re-wrap
allowed, never deleted); provider account CHECKs (webhook secret; every money route);
`schedules.setup_checkout_ref`/`setup_provider_account_id` set once while set up; reason,
outcome, kind and category CHECKs extended; `unmatched_payments_guard` (decided once);
`payout_lines` acknowledgement columns, set once; `payout_status_changes`;
`rate_check_payments`, `rate_check.last_counted_payment_ref`; `stuck_items`;
`totals_snapshots`, `totals_snapshot_cells` (append-only, no giver data). Every new table has
row security enabled and forced with `tenant_isolation`. Every new function has a fixed
search path, no PUBLIC execute, and only the grants it needs. The schema guard tests (tables,
grants, append-only, security-definer list, vocabularies, sealed and indexed columns) list the
new objects and fail on any they do not know.

### Package code changed only to keep the tree passing

audit writer calls `append_audit`; `Roles` calls `role_grant`/`role_remove` (steward
`effective_at = at + 24 h`); `authz.decide` mints; P09's step-up also sets
`code_confirmed_at`; P02 adds the new key before retiring the old (the guard needs it); P02's
rotation lists the new sealed and indexed columns; the ledger accepts `at=` and knows the two
new gift-event reasons; P05, P06, P07 pass `at=` and the two new `PaymentFacts` fields (interim
values, marked); P06 maps `NEVER_CONFIRMED` to its old branch (marked) and implements
`set_setup_checkout`; providers implement `fetch_payment_method` minimally and report
`refused_routes` (the Fake all routes, Stripe only the four it probes, so no Stripe key is
safe until P04's fix); the Fake's new controls raise `NotImplementedError` (marked); notify
lists the four new kinds and words for the new alerts (templates not built, marked).

## 3. Proofs by removal (R7)

Each protection was removed by one textual change (script in the session scratchpad,
`mut/run.py`), the named test run, and the file restored. All 45 were caught:

audit backdating; audit INSERT revoked; audit only in its own church; roles INSERT/DELETE
revoked; steward only from another active officer; steward waits a day; last active officer
kept; role change logged in the same statement; church moves itself only pending <-> active;
activation needs an active officer; activation needs the index key; first keys only in service
scope; key versions in order; a retired key stays retired; the newest key never retired;
active account has a webhook secret; active account refused every route; set-up page named
once; unmatched decided once; `kept_as_new_gift` removed; deposit line acknowledged once;
fee rates within limits; entered rate within limits; step-up needs a confirmed code;
`rate_check_payments` once per payment (first survived; the test now counts again at a later
time); hidden cell has no figure; row security on the new tables; the `Decision` proof; the
`Decision` resource in its own church; `require_decision_for`'s owner check; the policy floor;
policy immutability; strict policy keys; fee-rate limits in the contract; "safe" needs every
route; `NEVER_CONFIRMED` (not still-unknown) after the window; canonical outbox ids; IPv6 by
/64; lock references without spaces; a registry entry (the source scan); stuck items set aside
at the limit; stuck error codes are codes; `StrictAudit`'s key check; the shared church counter
(first survived because the guard only looked for the import; it now reads each function).

The two guard scans also test themselves on planted samples
(`test_the_scan_catches_*`).

## 4. Every FIX-PHASE marker, by package

- **tenancy:** `src/giving/tenancy/service.py` (class `Tenancy`);
  `tests/fixtures/real_stack.py` (`ready_church`, for the integrator).
- **vault-givers:** `src/giving/givers/api.py` (class `Givers`);
  `tests/integration/vault/support.py`.
- **ledger:** `src/giving/ledger/api.py` (class `Ledger`; `set_checkout_ref`;
  `set_next_attempt`).
- **providers:** `src/giving/providers/fake.py` (the new controls; `fetch_payment_method`),
  `probe.py`, `stripe_provider.py` (`fetch_payment_method`), `accounts.py` (class),
  `factory.py` (class); `tests/unit/providers/test_providers_interface.py`,
  `tests/unit/providers/test_providers_probe.py` (three).
- **checkout:** `src/giving/checkout/service.py` (class; the `PaymentFacts`).
- **scheduler:** `src/giving/scheduler/charging.py` (two), `resolver.py`.
- **webhooks:** `src/giving/webhooks/apply.py` (two).
- **reconcile:** `src/giving/reconcile/service.py` (class); `src/giving/vault/rotation.py`
  (its resealer).
- **auth:** `src/giving/auth/repo.py`, `auth/service.py` (class);
  `src/giving/vault/rotation.py` (its reindexer).
- **authz-audit:** `src/giving/authz/__init__.py`, `decide.py`, `roles.py` (two).
- **notify:** `src/giving/notify/outbox.py`, `notify/statements.py` (class).

## 5. Decided differently from the decisions file, and why

1. **Audit time (decision 17).** The program still passes `occurred_at` from its injected clock
   and it stays the hashed time (D8: tests move time; the 0001 chain and its verifier stay
   valid). The database adds `recorded_at` from its own clock and refuses an entry dated more
   than 5 minutes before the church's latest. "Cannot backdate" holds within that allowance; a
   plausible entry dated now remains possible for the program's login (note 0034).
2. **Church keys "in the same transaction" (decision 26).** Wrapping needs the master key, so
   `create_tenant` cannot make keys; `add_first_church_keys` is a separate function that
   `create_church` must call in the same `service_tx`. The database does not refuse a church
   created without keys (tests make thousands with their own vaults); it refuses to
   **activate** one without them.
3. **Steward delay only (decision 16).** The 24-hour wait applies to the steward role only, as
   the decision words it; other roles take effect at once.
4. **Totals design (decision 12).** Figures count by the date they were recorded, not the gift's
   tax date, so a month stops changing when it ends; statements keep the tax date. A cell hidden
   once stays hidden for the rest of the year (the price of the proof in note 0035).

## 6. Not done

- The reason pairing table was not moved into `contracts` (gap 67); it stays in
  `ledger/machine.py` (the foundations added the two new reasons there).
- The Fake's new controls and scenarios are vocabulary only; P04 builds them. Until then
  neighbours cannot script them.
- No `# VERIFY-WITH-STRIPE:` comments in code yet (P04); the list is
  `docs/dev/verify-with-stripe.md` (24 items).
- No lock-names table in the database; the names are constants in `LockName`.
- No column for "last successful payout pull" (reconcile F5); P08 is told to stop and say so if
  it needs one.
- Templates for the four new email kinds are not built (P11).
- The new totals, deposits and statements APIs and every other new Protocol member are
  contracts only; the brief assigns each.
- `ready_church` makes the first officer with a fixture insert, not `AuthService.invite_user`
  (its contract changed; P09 implements it).
