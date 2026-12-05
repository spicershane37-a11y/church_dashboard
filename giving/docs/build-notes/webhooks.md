# P07 Webhooks: hand-back note

Builder: one Claude Opus session, 2026-12-05, branch `worktree-agent-ad311e2c5d76f9868`
(cut from `claude/inspiring-gates-79ar6p` at `77ed73f`; not pushed, no pull request).
Package: `giving/src/giving/webhooks/`. Specification: `docs/giving/BUILD.md` P07,
`docs/dev/package-contracts.md` P07, `contracts/webhooks.py`.

**Set-up note.** The worktree was first created from `main`, which has no `giving/` folder.
It was moved to `77ed73f` (the brief's commit) before any work; nothing was written outside
the worktree. The session scratchpad turned out to be shared with other builders; early on I
wrote two log files at its top level (`baseline.log`, `check1.log`) whose names another
builder may also use. Everything after that went into `scratchpad/p07-webhooks/`.

## 1. What I built

| File | What it is |
|---|---|
| `src/giving/webhooks/__init__.py` | Exports `WebhookService`, `EventApplier`, `RetryLater`, `NOT_READY_GRACE`. |
| `src/giving/webhooks/service.py` | `WebhookService` implementing `WebhookApi`: `receive` (address -> `tenant_tx` -> `provider_for_account` -> verify on raw bytes -> mode check -> record -> apply in a savepoint -> outcome) and `catch_up` (per-church advisory lock, every account, cursor moved with each event). mypy proves it matches the Protocol. |
| `src/giving/webhooks/apply.py` | `EventApplier`: fetches the event's object and applies its **current** state through the owners: checkouts to `CheckoutApi.complete_checkout`; payments to `finish_attempt`/`move_gift` (or `record_unmatched_payment` plus an officer alert); refunds, disputes and returns to `record_adjustment`; card fees to `observe_payment_fee`; blocking failures to `GiversApi.set_payment_method_status`; receipts and failure notices to `enqueue_email`. |
| `src/giving/webhooks/repository.py` | All P07 SQL: claim (insert-or-lock) and finish a `provider_events` row; list accounts; move `events_cursor`/`events_caught_up_at`; one read-only look at an attempt's gift and status. |
| `tests/integration/webhooks/fakes.py` | Stand-ins: a signing `FakeProcessor`; a factory that finds accounts **only through row-level security**; `DbLedger`, which writes the real tables so the frozen schema's triggers judge every move P07 asks for (no savepoints of its own); a reduced checkout; spies for givers, reconcile, tenancy and `enqueue_email` (checks parameters and de-duplicates with the contract's own functions). |
| `tests/integration/webhooks/conftest.py` | `World`: a church, its account, gifts written as their owners write them, and the service under test. |
| `tests/integration/webhooks/test_webhooks_receive.py` | Verification (no, malformed, wrong-secret, stale, tampered, re-spaced, unparsable), header case, unknown church/account, church A's account at church B's address, church A's event at church B's address, disabled accounts, test/live both ways, odd events, replay, three concurrent deliveries, body never stored or logged. |
| `tests/integration/webhooks/test_webhooks_payments.py` | All 24 orders (each delivered twice) of a one-time bank gift's four events; all 6 orders of a recurring card gift with a dispute won; step-by-step delivery; fetched state over the message; settle, fail, block, retry dates, requires-action, cancelled, unknown resolved; late news of an old attempt; attempts of another gift or not yet visible; checkout routing (open, expired, completed, money on an open page); not-ready then ready; processor down; wrong object; objects P07 does not act on. |
| `tests/integration/webhooks/test_webhooks_corrections.py` | Refunds (pending, succeeded, failed, cancelled), disputes (open, lost, won), a refund before its payment, a correction for a still-processing gift, a correction larger than the gift; unmatched payments (second payment, open-checkout second payment, no or foreign reference, gift never appears, another church's gift, another account, another amount, cancelled gift, not yet succeeded). |
| `tests/integration/webhooks/test_webhooks_catch_up.py` | A missed day filled in; delivered events not reapplied; stop and resume at a waiting event; one run per church; every account, a failing one not stopping the rest; wrong mode or shape passed over; an event id too long to keep. |
| `tests/unit/webhooks/test_webhooks_rules.py` | Payment-state mapping, replies, mode matching, `storable` against the table's own check (Hypothesis), grace validation, and a source scan: P07 writes only `provider_events` and the two catch-up columns. |

## 2. What I did not build, and why

- **Payment-method events** (bank account verified, card expired or detached) are recorded
  and `ignored`: `GiversApi` has no way to find a saved method by the processor's reference
  (contract problem 3). A bank account waiting for micro-deposits therefore never becomes
  `active` through a webhook.
- **Blocking the schedules** that use a method blocked by a late failure: `SchedulerApi` is not
  on P07's list (contract problem 2). P07 blocks the method; the schedules are not touched.
- **Equal timing for 404 and 400** (`contracts.webhooks`: "same body and timing"):
  `WebhookReply` carries only a status. The body is I1's to make identical; P07 does no dummy
  work on the 404 path, so the two take different times.
- **The HTTP route** itself (I1), the schedule for `catch_up` (I1's command line or job
  runner), and a body size limit (I1, before the bytes reach P07).

## 3. Contract problems

1. **`package-contracts.md` P07 "May call" omits `TenancyApi`**, but `LedgerApi.move_gift` and
   `record_adjustment` need the church's `zone`, and the officer alert needs the church's
   "day". P07 calls `TenancyApi.get_settings(conn).time_zone`, read only, once per event. The
   brief's own list of what P07 calls includes tenancy; the contracts document should too.
2. **Asynchronous failures of recurring charges** (a bank debit failing days later) are seen
   only by P07. The retry rules and the "block the method and its schedules" rule
   (`contracts.scheduler`) belong to P06, which P07 may not call. What P07 does: block the
   method through `GiversApi`, set `next_attempt_on` with `LedgerApi.set_next_attempt` using
   the contract's own `next_retry_in_days`, and queue `gift_failed`. **Missing:**
   `SchedulerApi.block_schedules_using`. Either add `SchedulerApi` to P07's list, or P06 must
   block schedules whose method is `blocked` at its M9 re-check (it re-reads the method there).
3. **`GiversApi` cannot find a payment method by `payment_method_ref`** (nor a giver by
   `customer_ref`), so payment-method events cannot be applied (section 2). Suggested:
   `payment_method_by_ref(conn, ref) -> PaymentMethodRecord | None`.
4. **`LedgerApi` has no getter for one attempt**, and `finish_attempt`'s answer for an attempt
   that is already finished is unspecified (error, or a harmless repeat). P07 must know
   whether the payment's attempt is still open and belongs to this gift, or an old attempt's
   late "failed" would move a gift a newer attempt has moved on. A test proved the hole with a
   ledger that accepts a same-value repeat. **What I did:** `repository.attempt_state` reads
   `gift_attempts (gift_id, status)` directly (read only; no write to the ledger's tables).
   Suggested: `LedgerApi.get_attempt`.
5. **`UnmatchedReason` has no code for "names a cancelled gift"**; P07 uses
   `unknown_reference` with `claimed_gift_id` set.
6. **The officer alert's `subject_id` is the processor's payment reference**, which must fit
   the de-duplication pattern (`[A-Za-z0-9_.-]{1,64}`). Stripe's `pi_` ids do; a longer or odder
   reference would make the event fail. `record_unmatched_payment` returns a bool, not the row
   id, so the row id cannot be used instead.

None of these stopped the build; no `# CONTRACT GAP:` code was needed.

## 4. Assumptions other packages must share

- **P04.** `verify_webhook` raises `WebhookRejected` for every bad message (header names
  matched in any case). `fetch_event_object` returns the object the event names (same kind and
  ref; P07 fails the event otherwise). `PaymentState.reference` is the gift id and
  `attempt_reference` the attempt id. `list_events_since` returns events after the cursor,
  oldest first, and the cursor is an event id. `provider_for_account` raises `NotFound` for an
  account the church's transaction cannot see, and works for any status.
- **P03.** `get_gift` raises `NotFound` for a gift not visible; `move_gift` to the current
  status returns the gift unchanged; `record_adjustment` returns `None` and
  `record_unmatched_payment` returns `False` for a repeat; a refused move or insert surfaces as
  a `GivingError` (normally `Conflict`). P07 runs `finish_attempt` in its own savepoint and the
  whole application in another, so a refusal that leaves PostgreSQL's transaction aborted is
  contained. **P07 passes `PaymentFacts` only on a move to `succeeded`**, so a failed or
  processing gift never gets a `payment_ref` from P07. A raw `psycopg` error is not caught:
  the whole transaction rolls back, I1 answers 500, and the processor sends it again.
- **P05.** `complete_checkout` is idempotent and raises `NotFound` when the checkout's
  reference is not (yet) visible. For a gift that is `pending` with a `checkout_ref`, P07
  never moves the gift itself: it fetches the checkout and calls `complete_checkout` (one
  completion path). P05 queues the receipt for checkout gifts; P07 queues it when P07 moved
  the gift (de-duplicated per gift either way).
- **P06.** The number of failures used for `next_retry_in_days` is the attempt's
  `attempt_no` (a `not_sent` attempt counts, so at worst one retry fewer). P07 sets
  `next_attempt_on` only for saved charges of recurring gifts.
- **P08.** `observe_payment_fee` is called for each event that brings a succeeded **card**
  payment of one of our gifts whose fee is known (`fee_cents` set or
  `fee_billed_separately`). Several events can bring the same payment, so it **must be
  idempotent per payment reference**, or one payment could count as two clean matches.
- **P11.** `enqueue_email` returns `None` for a repeat. P07 queues `gift_receipt`,
  `gift_failed` (giver) and `officer_alert` / `unmatched_payment` (officers, `day` in the
  church's zone).
- **Everyone.** "Not ready yet" lasts `NOT_READY_GRACE` (1 hour, configurable) from the
  processor's event time; after it a payment naming nothing visible is recorded as unmatched
  and anything else fails. An outcome of `failed` is final: a repeat is answered from the
  record and nothing is fetched again.

## 5. Proofs: each protection, its test, and the removal that made it fail

Script: `scratchpad/p07-webhooks/remove.py` (copy `giving/`, one textual change, run the
named tests against one throwaway PostgreSQL). Every row below **failed** with the change and
passes without it.

| Protection removed | Test that then fails |
|---|---|
| Signature verification (event read without checking) | `test_an_event_that_fails_verification_is_refused_and_not_recorded` (6 cases), `test_an_event_for_church_a_posted_to_church_bs_address_fails_verification` |
| Test/live mode check | `test_a_live_event_on_a_test_account_is_refused`, `test_a_test_event_on_a_live_account_is_refused` |
| Storable-event check | `test_an_event_too_odd_to_record_is_refused` |
| Stop at a repeat of a finished event | `test_a_replayed_event_is_answered_from_the_record_and_applied_once`, `test_a_payment_of_ours_without_its_attempt_fails_and_changes_nothing` |
| Savepoint around applying | `test_a_correction_larger_than_the_gift_fails_and_the_event_is_still_recorded`, `test_a_payment_with_no_method_kind_anywhere_cannot_succeed_a_gift` |
| Savepoint around `finish_attempt` | `test_an_answer_the_open_attempt_cannot_take_changes_nothing` |
| Act only through an open attempt | `test_late_news_of_an_old_attempt_does_not_move_the_gift_back` |
| Failures move the gift only through that attempt | same |
| Fetched object must be the one named | `test_an_object_other_than_the_one_named_is_refused` |
| Claimed gift must be on this account | `test_a_payment_on_another_account_naming_our_gift_is_unmatched` |
| Second payment for a succeeded gift | `test_a_second_payment_for_one_gift_is_unmatched_and_the_officers_are_told`, `test_a_second_payment_on_an_open_checkout_goes_to_the_same_place` |
| Money for a cancelled gift | `test_money_for_a_cancelled_gift_is_unmatched` |
| Amount must equal the gift's total | `test_a_payment_of_another_amount_is_unmatched` |
| Unmatched recorded only once money is taken | `test_an_unmatched_payment_is_recorded_only_once_it_has_taken_money` |
| Pending checkout gifts go through `complete_checkout` | `test_money_on_a_page_that_is_still_open_is_tried_again_later`, `test_a_failed_try_on_an_open_page_is_ignored` |
| "Try later" while not ready | `test_a_payment_for_a_gift_not_yet_committed_is_tried_again_and_then_applied` |
| "Try later" ends after the grace | `test_a_payment_for_a_gift_that_never_appears_is_unmatched_after_the_grace` |
| Refund reversal recorded | `test_a_failed_refund_seen_only_at_the_end_still_nets_to_zero` |
| Dispute reversal recorded | `test_a_dispute_is_recorded_by_its_current_state[won]` |
| Payment applied before its correction | `test_a_refund_arriving_before_its_payment_applies_the_payment_first` |
| Method blocked after a blocking failure | `test_a_failure_that_closes_the_account_blocks_the_method_and_ends_retries` |
| Retry date after a late failure | `test_a_bank_debit_that_fails_later_is_scheduled_for_its_retry` |
| Catch-up's per-church lock | `test_only_one_catch_up_runs_per_church` |
| Catch-up stops at a waiting event | `test_catch_up_stops_at_an_event_that_must_wait_and_resumes_there` |
| Catch-up's mode and shape check | `test_events_of_the_wrong_mode_or_shape_are_passed_over` |
| One failing account does not stop the rest | `test_every_account_of_the_church_is_caught_up_and_a_failing_one_does_not_stop_the_rest` |
| Fetch failure means "try later" | `test_a_processor_that_cannot_be_reached_means_try_later` |
| Body never logged | `test_the_body_is_never_stored_or_logged` |

**Not proved by removal, and why:**

- *The attempt must belong to this gift* (`apply._finish_attempt`). Removing it leaves
  `test_a_payment_naming_another_gifts_attempt_fails` passing: the database's foreign key
  (a gift event names only an attempt of its own gift) refuses the move, and the savepoint
  rolls the attempt change back. Two guards; the test holds with either.
- *The church comes only from the address.* There is no line to remove: `receive` has
  nothing but the address to choose the church, and the fake factory finds the account with
  no church filter, so row-level security (Phase 0) alone hides church A's account from
  church B (`test_church_as_account_at_church_bs_address_is_not_found`). An attempt to make
  the code look the account up outside a church transaction found nothing, which is that
  separation working.
- *Fetch, never trust the message.* The message carries no state to trust, so there is no
  "trusting" variant to switch to; `test_the_message_is_never_trusted_only_the_fetched_state`
  shows the fetched state wins over the event type.

## 6. Check results

`bash scripts/check.sh`, Python 3.13.18, PostgreSQL 16 (throwaway local cluster):

```
== ruff check                     All checks passed!
== ruff format --check            149 files already formatted
== mypy --strict src              Success: no issues found in 50 source files
== bandit -q -r src               (no output)
== pip-audit                      No known vulnerabilities found
== pytest --cov --cov-branch      929 passed
                                  TOTAL 2439 statements, 0 missed, 434 branches, 0 partial: 100%
== core/ and db/ alone            TOTAL 351 statements, 0 missed, 84 branches, 0 partial: 100%
All checks passed.
```

The package on its own (`pytest tests/integration/webhooks tests/unit/webhooks
--cov=giving.webhooks --cov-branch`): 128 passed; 392 statements, 116 branches, **100%**
line and branch. One `# pragma: no cover` (`repository.claim_event`: the row it just
inserted or locked cannot vanish). No new dependency. `apply.py` is about 590 lines; it is
one idea (applying one fetched object) but longer than the 300-line guideline for one change.

How to run: `cd giving && .venv/bin/pytest -q tests/integration/webhooks tests/unit/webhooks`.

## 7. For the integrator

```python
webhooks = WebhookService(
    pool=pool,
    providers=provider_factory,
    clock=clock,
    vault=vault,
    ledger=ledger_api,
    checkout=checkout_api,
    givers=givers_api,
    reconcile=reconcile_api,
    tenancy=tenancy_api,
    enqueue_email=notify.enqueue_email,
)
```

- Route `POST /hooks/{tenant_id}/{provider_account_id}` (`contracts.webhooks.WEBHOOK_PATH`):
  parse both ids with `core.ids.parse_id` (a bad id answers 404, the same as an unknown
  one); read the **raw request bytes** before anything parses them; pass the headers as
  received; answer `reply.status_code` with an identical short body for 400 and 404; no CSRF
  or session middleware on this route; cap the body size before reading it.
- Never route webhooks by slug, by a header, or by anything in the body.
- Schedule `catch_up(tenant_id)` for each of `TenancyApi.active_tenants` (for example hourly,
  and once at start-up). It takes its own advisory lock and returns at once if another worker
  holds it; it uses two pool connections at a time.
- Logs from `giving.webhooks.service` carry event ids, types, outcomes and error class names
  only. Keep request-body logging off for this route in I1's middleware.
- Contract problems 2 and 3 need a decision (P06 or a contract change) before recurring bank
  giving is complete.
