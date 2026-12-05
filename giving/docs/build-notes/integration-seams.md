# Integration of the eleven fix-phase packages: hand-back

Builder: the integration session, 2026-12-05/06, in the main checkout on
`claude/inspiring-gates-79ar6p` (not pushed, no pull request). Inputs: the eleven `fix-*.md`
hand-backs, `DECISIONS-AFTER-REVIEW.md` (R1-R7, binding), `contract-gaps.md`, BUILD.md
sections 2 and 4, `docs/dev/package-contracts.md`, and the lead's four decisions given with the
task (10-day retry wording; a disabled user is never brought back; the "confirm this change"
email carries no giver name; jobs skip churches still pending).

Start: commit `f885f9e` (the eleven branches merged cleanly as text). One collection error
(`look_up_giver`), 22 failing tests (19 of them strict `xfail` marks that now passed) and 4
`xfail` still failing. End: see section 8.

Commits, oldest first:

| Commit | What |
|---|---|
| `31fe4f1` | R5 for the key probe: `probe` / `activate_probed` / `reprobe(pool, ...)`; `ChurchAdmin.activate_processor(pool, tenant_id, ...)` |
| `7ce3108` | Ledger records a late success of a `requires_action` payment; webhook tests on the real ledger and givers |
| `c46aaf7` | `finish_attempt(expect=)`: an `unknown` attempt goes `not_sent` only from its resolver |
| `6041363` | `build_real_stack` wired as the wiring map says; `ready_church` through the real packages; every xfail and stand-in removed |
| `21ecdd3` | `settle_unknown` passes `expect=unknown` |
| `c5cb080` | Migration 0003; a disabled user is never brought back |
| `ca46bf4` | Notify wipes an erased giver's address; re-seals the recipient column |
| `db0a409` | Reconcile: `payout_pulls`, writes its acknowledgement audit entries, re-seals notes |
| `f00e289` | Providers re-seal their two sealed columns; `vault/rotation.py` FIX-PHASE markers finished |
| `9428faf` | New `AlertCode`s / `StuckKind`; P01 calls P10's `check_policy_change`; `ChurchProfile.display_name` |
| `2d6bc27` | 10-day retry wording on both permissions; the change email names no giver; docstrings, ADRs |
| `69b577c` | `churches_for_mail`; pool sizing; wiring map and jobs table |
| `522d6fa` | `PaymentProvider.create_customer`; one customer per giver before the first page (decision 5) |
| `2c2ebbb` | R5 between P07 and P05: `complete_checkout(read_ahead=)`; return page reads before locking |
| `7b824f8` | Scheduler locks attempts through `LedgerApi.get_attempt(for_update=True)` |
| `bcbf9ca` | Migration 0003 tests, removal-proof gaps closed, CHANGELOG |
| (this note) | BUILD.md schema table, this hand-back |

## 1. What did not fit, and what was changed (by package)

### Shared test support (`tests/fixtures/`)

* `build_real_stack` built six services with arguments their fixes had changed. Now:
  `Tenancy(first_keys=first_church_keys(vault))`; `CheckoutService(pool=)`;
  `WebhookService(scheduler=)`; `Roles(enqueue_email=)`; `ProviderAccounts(tenancy=,
  enqueue_email=)`; `AuthService(audit=, vault=)`; `Reconciler(audit=, tenancy=)`;
  `ChurchAdmin(enqueue_email=)`; and `Guard`, `Totals`, `Deposits` are part of the stack.
* `ready_church` made its officer with placeholder sealed bytes, so the real outbox could not
  open any officer's address and five packages re-sealed it in their own harness. Now the
  church is made by `create_church` (first keys in the same transaction), the officer invited
  by P09's `invite_user` (really sealed), made officer by P10's `Roles` with the operator
  principal, and the processor connected in `ChurchAdmin`'s three steps, then activated and
  switched on through `ChurchAdmin`. The one step not driven is the officer's first sign-in
  (link and enrolment, P09's own subject): the authenticator seed is sealed as `enrol_totp`
  seals it and the row set `active`. Every re-seal workaround was removed (checkout support,
  scheduler harness, providers, reconcile real stack, notify real stack, authz roles).
* `strict.py` gains `StrictOutbox` (exact parameters, a valid de-duplication key, officers'
  alerts to officers only, repeats queue nothing).
* `populate_church` fills `payout_pulls`.

### P01 tenancy

* `activate_processor(pool, tenant_id, actor, account_id, *, at)` (was `conn`): `decide` in a
  short transaction, P04's probe with none open, then `decide` again and the store and audit
  entry in one transaction (R5). The `CheckViolation` savepoint mapping is gone: P04's
  `probe` refuses an account without its secret before opening any key, and a secret is never
  removed, so the database refusal was unreachable (`ACCOUNT_NOT_READY` removed with it).
* `change_settings(..., second=)` calls P10's `check_policy_change` before storing a policy
  (review authz F11: widening who sees names or grants roles, or lowering the threshold,
  needs a second stepped-up officer) and alerts every officer (`POLICY_CHANGED`) on every
  stored policy change. `ChurchAdmin` now needs `enqueue_email`.
* `churches_for_mail(conn)` (service scope): every church, for the outbox and sign-in queue.
  See section 6, item 1, for why.

### P02 vault and givers

* `vault/rotation.py`: both FIX-PHASE markers finished. The acknowledgement notes and
  `outbox_emails.recipient_sealed` are re-sealable since 0003 (docstring now says which
  columns keep old keys, and lists every package's resealers). The sign-in requests marker
  now says what P09 does (deletes old-version rows).
* The givers test called a module function `authz.look_up_giver` that P10 had made a method of
  `Guard`; it now uses the stack's real `Guard`.

### P03 ledger

* `_check_attempts`: an attempt that ended `requires_action` carrying a payment may still take
  that money (it is why M2 blocks a new attempt). A success of **that** payment is now recorded
  through it (R4); another payment is still refused. P07's real-stack test of a late 3-D
  Secure success failed on the real ledger without this.
* `finish_attempt(..., expect=)`: a precondition read under the row lock; an `unknown` attempt
  moves to `not_sent` only with `expect=unknown` (the resolver, `settle_unknown`). P06's
  shared problem 4.
* Contract docstrings: `breakdown` returns net-zero cells with their givers (it already did;
  now tested and stated); `unsettled_gifts_in_year` says what the code counts.

### P04 providers

* R5: `probe(pool, tenant_id, account_id) -> ProbedAccount` (key opened and audited in a
  committed transaction, probe with none open), `activate_probed(conn, probed, *, at)` (row
  locked and re-checked; refuses a `ProbedAccount` it did not make or one of another church),
  `reprobe(pool, tenant_id, account_id, *, at)`. `probe_and_activate` is gone.
* `create_customer(*, reference, idempotency_key)` (Stripe: `POST /v1/customers` through the
  one door, our reference only; Fake: kept per key) and `customer_idempotency_key_for`.
* `providers/rotation.py`: `provider_resealers(...)` for `key_sealed` and
  `webhook_secret_sealed`. Nobody re-sealed them, so a church's old seal key could never be
  retired while it had a processor account.
* `verify-with-stripe.md`: P04's three notes (item 1 discriminator, item 2 balance transfers
  and Issuing/Treasury risk, item 14 customers) and a new item 25 (a bank debit's
  `succeeded_at`), marked in `stripe_shapes.py`.

### P05 checkout

* Decision 5 (P05 shared problem 2): `start` first checks the request exactly as before
  (nothing written if refused), reads the giver's customer under `LockName.CUSTOMER`, makes it
  with no transaction open, keyed by the giver, and stores it set-once (another start's stays).
  Two pages opened at once now share one customer, so review F1's trigger is gone; the
  money-first path is still proved (an erased giver; unit tests with a giver recorded with no
  customer).
* `complete_checkout(..., read_ahead=CheckoutReadAhead)`: P07 hands over the payment and method
  it read with no transaction open (R5, P07 shared problem 4). The return page reads both before
  any row lock (still inside the request's transaction: section 7).
* The "repeating gift could not be started" alert is `SCHEDULE_NOT_STARTED` (was `EVENT_FAILED`).
* Bank permission wording now states the retries too (lead decision); new DRAFT versions.
* Tests: the interim neighbour members and the `NEEDS_NEIGHBOURS` twins' marks are gone;
  `pure_giving` is the same world as `giving`.

### P06 scheduler

* The run's refused-unsent path passes `expect=started`, the resolver's never-confirmed path
  `expect=unknown`; attempt row locks go through `LedgerApi.get_attempt(for_update=True)`
  (`lock_attempt_status` removed; P06 shared problem 6).
* Harness: the stand-in for `gift_skipped` / `gift_not_confirmed` and the officer re-seal are
  gone; the real outbox queues both.

### P07 webhooks

* Tests run on P03's real `Ledger` (a recording subclass only) and P02's real `Givers`
  (`ContractLedger`, `ContractGivers` gone).
* Five tests expected no officer alert where the real scheduler's `record_failure` raises
  `gift_failed_final` (a final failure, R1), and one expected a one-time bank gift's method to
  stay active where the scheduler blocks a closed account (decision 7: its rules alone). The
  expectations now follow the scheduler; the tests still prove what they were written for.
* Completing a checkout reads its payment and saved method ahead (`NeedsFetch` kind
  `method`; a method it cannot read is noted, not fatal) and passes them to P05.
* Catch-up of an account that fails is `StuckKind.EVENTS_CATCH_UP` (was `PROVIDER_EVENT`).
* `WebhookService` is built with `scheduler=` everywhere (it stays optional in the signature;
  making it required is a later clean-up, section 6).

### P08 reconcile

* `ReconcileApi.acknowledge_status_change` joins the contract (audit action
  `payout.status_change_acknowledged`, keys `payout_id`, `change_id`, `ack_code`).
* Lead decision: reconcile writes `acknowledge_deposit_line` itself, in the same transaction.
  Both acknowledgements now take `by: Principal` (a church user of this church; another
  church's principal is `Conflict`); the caller uses `decide`, not `Guard.require`, so the entry
  is written once.
* Sign-off reads `payout_pulls` (migration 0003): every non-pending account, and every account a
  payout of the month came from, needs a pull that read and recorded all its payouts, finished
  after the month settled and reaching back to the month's start. A month with no payout can
  now be signed (P08's limit). The `payouts.updated_at` stand-in (`mark_seen`, `seen=`) is gone.
* `AckNoteResealer(seal=, open_sealed=)` re-seals both note columns by compare and swap.

### P09 auth

* `user_by_email_index` never returns a disabled user; `insert_user` conflicts only with a live
  one (migration 0003's partial unique index). Inviting a disabled user's address makes a fresh
  account; the old row stays disabled for good (the database refuses a way back).
* The test that re-activated a disabled user to prove revocation now checks the revoked rows
  directly and that re-activation is refused.

### P10 authz-audit

* `contracts.authz.TotalsApi` no longer names `protect_totals`, and says all funds together is
  shown for the year only; ADR 0035 likewise.

### P11 notify

* `forget_giver` and delivery's `giver_erased` path wipe the recipient (a sealed empty value)
  as well as the parameters (review N6, now possible).
* `OutboxRecipientResealer` / `outbox_resealers(...)` (review N16, now possible).
* `ChurchProfile.display_name` opens the receipt when set (P11 shared problem 4).
* Words for `SCHEDULE_NOT_STARTED` and `POLICY_CHANGED`.

### Contracts and docs

* `contracts/email.py`: `AlertCode.SCHEDULE_NOT_STARTED`, `POLICY_CHANGED`.
* `contracts/stuck.py`: `StuckKind.EVENTS_CATCH_UP`.
* `contracts/settings.py`: `ChurchProfile.display_name` (the profile JSON gains the key).
* `contracts/provider.py`, `checkout.py`, `ledger.py`, `reconcile.py`, `tenancy.py`, `auth.py`,
  `audit.py` as above.
* `db/pool.py`: `pool_size_for(requests, jobs)`, two connections per request and job (the
  committed read log, decision 15); `make_pool` itself accepts any size, because the
  separation tests use a one-connection pool on purpose.
* `docs/dev/package-contracts.md`: wiring map and jobs table match `build_real_stack`, with
  every resealer and reindexer. ADRs 0035, 0040; BUILD.md section 5; `CHANGELOG.md` (every
  builder's entry, and the integration's).

## 2. Migration 0003 (`migrations/0003_integration.sql`)

0001 and 0002 untouched.

1. `sealed_value_upgrade(tenant, old, new)`: true only when `new` is sealed under the church's
   **current** seal key and that is newer than `old`'s.
2. `payout_lines_guard` (0001) replaced: a signed month's line may change only by a re-seal of
   its note (nothing else in the row moves, `sealed_value_upgrade`). `payout_lines_ack_guard`
   and `payout_status_changes_guard` (0002) replaced: an acknowledgement is still made once and
   never edited; the note alone may be re-sealed forward.
3. `outbox_emails_guard`: a row that is no longer `queued` keeps its status; the recipient
   changes only to wipe it while cancelling (or on a cancelled row) or to re-seal it forward.
   `giving_app` gains `UPDATE (recipient_sealed)`.
4. `users`: the unique `(tenant_id, email_bidx)` constraint becomes a partial unique index over
   rows not `disabled` (plus a plain index); `users_guard` refuses any move out of `disabled`
   (and now fixes its search path).
5. `payout_pulls (tenant_id, provider_account_id, pulled_from, finished_at)`: append-only
   (triggers), row security enabled and forced with `tenant_isolation`, indexes on `tenant_id`
   and the account; `giving_app` SELECT, INSERT.
6. `stuck_items.kind` accepts `events_catch_up`.

Not added: `payment_methods.customer_ref` (P02 shared problem 1: the save rule already refuses
another customer's card, and decision 5 now makes the customer first); M2 ("no attempt after
money") as a database rule (P03 note: code only, as the brief chose).

## 3. Lead decisions applied

* **10 days.** The card permission already said "within 10 days of the date it was due". The
  bank permission said nothing of retries although bank debits are retried; it now says the
  same (up to two more times). A test ties both to `RETRY_RULES` and `RETRY_EXPIRES_AFTER`.
  ADR 0040 corrected. Emails name exact retry dates, not a duration.
* **A disabled user is never brought back.** Enforced in the database (0003) and by P09; tested
  (`test_inviting_a_disabled_users_address_again_makes_a_fresh_account`).
* **The "confirm this change" email carries no giver name.** The change wording has none and the
  template adds none; proved end to end on the real stack
  (`test_the_email_confirming_a_change_does_not_carry_the_givers_name`).
* **Jobs skip churches still pending.** `churches_for_jobs` already skipped a church that was
  never active (and kept one that stepped back, which may have money in flight). See section 6
  item 1 for the mail jobs.

## 4. Removal proofs (R7)

Script `/tmp/claude-0/s/782697927357/scratchpad/integrate/mut/run.py` on a scratch copy of
`giving/` (one textual change, the named tests, the file restored). Results in
`.../mut/proofs-run1.txt` and `.../mut/proofs-run2.txt`.

**45 removals, all caught** in the end. Three survived a first run and were closed: another
church's principal acknowledging (the stranger test used another church's *user*, which row
security already hid; a test now uses this church's officer under another church's principal),
the note resealer's compare and swap (a test now re-seals the same note from a second run in
between), and the giver's customer key (a test now starts a second gift while the first is
asking for the customer, and counts customers at the processor). Two removals make
`reseal_all` loop for ever; the runner counts a test that never ends as caught.

| Protection removed | Result |
|---|---|
| R5 probe: key opened and probed in one transaction | caught |
| R5 reprobe: probed inside the transaction | caught |
| R5 probe: a hand-made result activates | caught |
| R5 probe: another church's result activates | caught |
| R5 probe: status not re-checked under the lock | caught |
| R5 admin: decide not asked before the key is opened | caught |
| ledger: late success through another payment | caught |
| ledger: expect not checked | caught |
| ledger: unknown -> not_sent without expect | caught |
| db: a disabled user brought back | caught |
| db: one live account per address (index on every row) | caught |
| auth: the queue finds a disabled account | caught |
| db: a finished email queued again | caught |
| db: a queued email's address rewritten | caught |
| db: an address re-sealed under an older key | caught |
| db: an address re-sealed under a key that is not current | caught |
| db: a signed month's note re-seal refused | caught |
| db: a note rewritten with no upgrade | caught |
| notify: forget_giver leaves the address | caught |
| notify: delivery leaves an erased giver's address | caught |
| notify: recipient column not re-sealed | caught |
| reconcile: no acknowledge_deposit_line entry | caught |
| reconcile: no status-change entry | caught |
| reconcile: another church's user acknowledges | caught |
| reconcile: a pull that missed a payout counts | caught |
| reconcile: a pull from after the month's start counts | caught |
| reconcile: sign-off with no pull at all | caught |
| reconcile: note resealer overwrites a changed note | caught |
| reconcile: note resealer re-seals nothing | caught (the test never ends: reseal_all loops) |
| providers: keys not re-sealed | caught (the test never ends: reseal_all loops) |
| providers: an unopenable value stops the run | caught |
| tenancy: policy change not checked by P10 | caught |
| tenancy: policy change not alerted | caught |
| tenancy: churches_for_mail outside service scope | caught |
| checkout: no customer before the page | caught |
| checkout: customer made with the transaction open | caught |
| checkout: another start's customer overwritten | caught |
| checkout: a refused request makes a customer | caught |
| checkout: one customer key per giver | caught |
| checkout: not-started alert code | caught |
| wording: bank permission silent on retries | caught |
| webhooks: completion asks the processor inside the transaction | caught |
| checkout: read-ahead ignored | caught |
| checkout: return page asks the processor after locking | caught |
| pool: negative counts accepted | caught |

## 5. Tests changed and why (none weakened, none skipped, none deleted)

* Twenty `xfail(strict=True)` marks removed; each test now runs on the real neighbour.
* Expectations that changed because the real neighbour behaves as decided: P07's alert lists
  (the scheduler's final-failure alert, R1) and the closed bank account's method (blocked by the
  scheduler, decision 7); the tenancy tests' audit order (`provider.key_opened` is committed
  before `processor.connect` now) and `decide` count (activation asks twice, R5); the steward
  alert reaches `ready_church`'s officer too; the notify alert goes to the real officer; the
  reconcile sign-off fixture no longer adds an empty payout.
* Tests whose trigger the integration removed were re-pointed, not dropped: checkout F1 (two
  first pages no longer make two customers) now uses an erased giver, and a new test proves
  the two pages share one customer; P09's revocation test no longer re-activates a disabled user.
* Unit tests of completion with no customer on the giver now set that state explicitly (a giver
  from before decision 5).
* `test_the_stack_as_wired_pulls_payouts` is now identical to its neighbour (its stand-in is
  gone); kept.

## 6. For the lead

1. **Conflict between "jobs skip pending churches" and decision 27.** A church cannot be
   activated without an active officer, and an officer becomes active only by signing in with a
   link the outbox must send. If every job skipped a pending church, no new church could ever be
   activated. Chosen (the safer reading): every job that could touch money skips a church that
   was never active (`churches_for_jobs`), and the two jobs that only send what is already
   queued, outbox delivery and the sign-in queue, visit every church (`churches_for_mail`).
   Please confirm.
2. **Late success of a `requires_action` payment (money path).** The ledger now records it
   (R4: the money was taken). The attempt row stays `requires_action` while the gift is
   `succeeded`; the self-check does not flag this. If the lead prefers the attempt moved too, the
   attempt status machine needs a `requires_action -> succeeded` move (0001's trigger is generated
   from it).
3. **One-time bank gift that fails with a closed account**: the scheduler blocks the saved method
   and emails `payment_method_blocked` as well as `gift_failed`. Correct by decision 7; the giver
   gets two emails.
4. **Bank permission wording** gained a retry sentence (DRAFT, attorney to review with the rest).
5. **`WebhookService(scheduler=)`** is still optional in its signature (P07 kept it so); every
   wiring passes it. Making it required is a small follow-up.
6. **`ProbedAccount`'s proof** is a module-private object; any code could still import it. It
   guards against mistakes, not malice (as `Decision`'s does).

## 7. Not done, and why

* **R5 on the return page.** `CheckoutApi.complete_from_return(conn, ...)` receives the request's
  transaction, so its processor reads happen inside it. They now happen before any row lock is
  taken, which removes the lock held across HTTP, but the transaction itself is open. Fixing it
  fully means the contract takes the pool and church (I1 builds the page; no I1 yet).
* **"History" of a pending church** is still `updated_at <> created_at` (P01 shared problem 2);
  an `activated_at` column needs `set_tenant_status` (an owner function) changed. Not needed for
  correctness with a real clock.
* **Reconcile's set-aside account subject** still uses `StuckKind.PAYOUT` with `account:<id>`
  (only P07's catch-up moved to the new kind).
* **`AuthApi.reset_authenticator` takes no `vault`** in the contract (P09's optional keyword
  remains; the wiring passes `AuthService(vault=)`).
* **`GiversApi.find_by_email_index`** (P09 shared problem 3) and
  **`link_allowed_across_churches` on `AuthApi`** (problem 5): unchanged, documented by P09.
* **`access.denied` audit action** (P10 shared problem 3): unchanged.
* The authz deposits and totals tests keep their strict, docstring-exact stand-ins for
  `deposit_lines` and `breakdown` beside the real-stack test at the end of each file (they let a
  test set each line or cell exactly).

## 8. Checks

`bash scripts/check.sh` at commit `c145e22`, against a fresh database cluster (no
`GIVING_TEST_DATABASE_URL`): ruff, ruff format, `mypy --strict src`, bandit and pip-audit clean;
**4441 passed**, line and branch coverage 100.00% (12109 statements, 2972 branches, none
missed); the scripts' own suite 100%; exit 0.

* `xfail` in `tests/`: **0** (20 removed in this phase).
* `FIX-PHASE` in `src/`: **0**.
* Removal proofs (R7): kept outside the repo; every proof in the final runs was caught (the
  three that survived first runs were closed with new tests, then caught on re-run).
