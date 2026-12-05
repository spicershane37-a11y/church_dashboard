# Review: P07 Webhooks (`giving/src/giving/webhooks/`)

Reviewer: adversarial review session, 2026-12-05, merged tree `claude/inspiring-gates-79ar6p` (`f164f9d`).
Scratch copy and throwaway PostgreSQL 16 on port 55407. Demonstration tests and the mutation script are kept
outside the repository (`scratchpad/review-webhooks/tools/`).

## Findings

| ID | Sev | What | Evidence | Fix |
|---|---|---|---|---|
| F1 | HIGH | **A late blocking failure on a removed method is never recorded.** If the giver removed the bank account while a debit was still processing, and the debit then fails with a blocking code (`account_closed` etc.), `_after_recurring_failure` calls `GiversApi.set_payment_method_status(BLOCKED)`. P02 refuses `removed -> blocked` (`givers/api.py:61-70, 403-404`) with `Conflict`. The `Conflict` aborts the whole apply savepoint, so the attempt finish and the gift's move to `failed` are rolled back too. The event is recorded `failed`, which is final. Later events for the same payment fail the same way, and catch-up treats them as repeats. The gift stays `processing` for good: the giver is not told, nothing retries, no person is alerted. **Demonstrated.** | `apply.py:379-382`, `service.py:154-157`. Demo `test_demo_a_removed_method_then_blocking_failure_leaves_gift_processing` (P02's transition rule): `reply 200 failed`, `gift processing`, `attempt processing`, event `('failed', 1, True)`. Second event also `failed`. `catch_up` applied 0. | Block only from `active`/`pending_verification`, as P06's `block_method` does (`scheduler/charging.py:357`). Better: hand the whole after-failure step to P06's `Scheduler.record_failure` (F6). Run the side effects (block, retry date, email) in their own savepoint, so a refusal there cannot undo the gift's move. |
| F2 | HIGH | **One event the processor cannot answer stops catch-up for that account forever.** Every `ProviderError` from a fetch becomes `retry_later` (`service.py:149-153`). This includes permanent ones: P04 raises `ProviderError` for "no such object" (`providers/fake.py:656-660`), for an unparsable or non-USD object, and for a refund without `payment_intent` (`stripe_provider.py:386-392`, `stripe_shapes.py:149-152, 393-394`). Catch-up stops at a `retry_later` event and does not move the cursor (`service.py:205-206`). It does the same for an over-long event id (`service.py:198-200`). There is no cap on tries and no alert. Every later event on the account, including real gift settlements, is never caught up. After Stripe's 30-day event retention the cursor id itself disappears, and listing then fails on every run. **Demonstrated.** | Demo `test_demo_a_vanished_object_stops_catch_up_for_good`: across 7 daily runs, `applied 0`, cursor `None`, and the settled gift stays `processing`. | Separate transient errors (`ProviderUnavailable`, `OutcomeUnknown`) from permanent `ProviderError`. After the grace (or N tries), record the event `failed`, alert the officers, and let catch-up move past it. Never let one event pin the cursor. |
| F3 | HIGH | **`failed` is terminal and silent.** Any `GivingError` (after the grace period) finishes the event as `failed`, with one `log.warning` and nothing else (`service.py:154-157`). There is no alert, no `needs_person`, and no list for the self-check (M7). Cases where money was taken but nothing is recorded: a succeeded payment whose attempt is not visible (`apply.py:331-334`); one with no method kind (`apply.py:578-581` with ledger `InvalidInput`); one whose `payment_ref` fails the alert de-duplication pattern (hand-back problem 6: `enqueue_email` raises, and the unmatched row is rolled back with it); and a correction the ledger refuses (`test_a_correction_larger_than_the_gift_fails_...`). For a `processing` bank gift no resolver ever looks again. **Demonstrated** by the builder's own tests, which assert `failed` and no alert: `test_a_payment_whose_attempt_is_not_visible_yet_waits_then_fails` and `test_a_payment_with_no_method_kind_anywhere_cannot_succeed_a_gift`. | `service.py:154-157` | Queue an `officer_alert` (a new `AlertCode`, e.g. `event_failed`, subject = event id) in the same transaction as the `failed` outcome. Let `ReconcileApi`'s self-check count `provider_events` with outcome `failed`. |
| F4 | MEDIUM | **One account that cannot be opened stops catch-up for every account of the church.** `provider_for_account` is called outside any `try` (`service.py:189-190`). A `ConfigError`, a vault failure, or `check_api_key` on a retired account propagates out of `catch_up`, and the accounts after it are never read. The builder's "a failing one does not stop the rest" test covers only a listing failure. **Demonstrated.** | Demo `test_demo_an_account_that_cannot_be_opened_stops_catch_up_of_every_other`: `catch_up raised ConfigError` three times; the healthy account's cursor stays `None`. | Wrap the per-account bind and loop in `try/except GivingError` (log the class name, continue). |
| F5 | MEDIUM | **Every unauthenticated POST opens the church's API key and webhook secret and writes to its audit chain.** `receive` binds the account before verifying (`service.py:118`). P04's bind unseals the API key and the secret and calls `audit(... KEY_OPENED)` every time (`providers/factory.py:114-136`). A 400 return happens inside `tenant_tx`, which commits. Anyone with the address (in Stripe's dashboard and in logs) can grow a church's hash chain and contend its chain lock without limit. **Demonstrated.** | Demo `test_demo_unsigned_posts_each_open_the_key_and_write_an_audit_entry` (P04's real `DefaultProviderFactory`): five `b"garbage"` posts give `[400]*5` and 5 `provider.key_opened` entries. | P04: a verify-only binding that opens only the webhook secret, with one audit entry per verified event or a counter. I1: a rate limit per address before `receive`. |
| F6 | MEDIUM | **A second, divergent copy of the retry rules.** P07 counts failures as `attempt.attempt_no` (`apply.py:384`), so `not_sent` and `expired` attempts count and a retry the rules allow can be dropped. P07 never blocks the method's schedules and never sends `payment_method_blocked`. P06 has already built `Scheduler.record_failure` for exactly this case (`scheduler/service.py:82-95`, `charging.py:300-345`). That version counts `failed`/`requires_action` attempts, blocks schedules, emails, and skips removed methods. If both are wired, the giver gets different retry dates depending on which package saw the failure. **Suspected** (code reading). | `apply.py:366-386` against `scheduler/charging.py:300-326` | Integrator: replace `_after_recurring_failure` with a call to `SchedulerApi`/`Scheduler.record_failure`. Add `SchedulerApi` to P07's "May call". |
| F7 | MEDIUM | **The hand-back is wrong on contract problem 2.** It says "Missing: `SchedulerApi.block_schedules_using`", but the method is in the frozen contract (`contracts/scheduler.py:238-240`) and implemented (`scheduler/service.py:79-80`). The only gap is P07's "May call" list. The note also does not mention P06's `record_failure`. | hand-back `webhooks.md:50-56` | Correct the note. Decide F6. |
| F8 | MEDIUM | **The database transaction and row locks are held across processor HTTP calls.** `receive` keeps `tenant_tx` (and the `provider_events` row lock from `claim_event`) open through `fetch_event_object`, `fetch_checkout`, `fetch_payment`, and P05's own fetch inside `complete_checkout`. When the processor is slow, a burst of webhooks takes every pooled connection (`db/pool.py:75`, default 10) and blocks every church's pages and jobs. **Suspected.** | `service.py:116-130`, `apply.py:148, 231, 466` | Verify and claim in one short transaction, fetch with no transaction open, then apply in a second transaction that re-locks the event row. Or enforce short processor timeouts and a separate pool for webhooks. |
| F9 | LOW | **A late success of a finished attempt moves the gift to `succeeded` while another attempt is open.** "Money taken is applied whatever the attempt's state" (`apply.py:301`). The open attempt is left `processing` for good, and its own payment becomes `duplicate_payment`. The retry rules make this rare: `authentication_required` is not retried. **Demonstrated.** | Demo `test_demo_late_success_of_old_attempt_succeeds_gift_with_open_attempt`: gift `succeeded`, attempt 2 `processing`, unmatched `duplicate_payment`, attempt 2 still `processing`. | When another attempt of the gift is open, record this payment as unmatched (with an alert) instead of moving the gift. Or have the ledger refuse success while a different attempt is open. |
| F10 | LOW | **Dispute inquiries are booked as money out.** P04 maps every unknown dispute status, including `warning_needs_response` and `warning_under_review` (inquiries, no funds withdrawn), to `OPEN` (`stripe_shapes.py:112-116, 415`). P07 records a `dispute` adjustment for `OPEN` (`apply.py:438-445`). The books are short until the inquiry closes. **Suspected.** | as cited | P04: an `INQUIRY` status. P07: no adjustment until funds are withdrawn. |
| F11 | LOW | **A return is always the full amount** (`apply.py:397-404`). With an earlier partial refund, refund plus return can exceed the gift. The ledger checks each adjustment alone (`ledger/api.py:427-428`), not their sum. **Suspected.** | as cited | Ledger: check the cumulative sum of adjustments against the total. |
| F12 | LOW | **An existence oracle on the address.** 404 and 400 differ in status code (required by the contract), and P07 does no matching work on the 404 path (admitted). UUIDs make enumeration impractical. | `service.py:118-125` | Accept, or answer 400 for both. |
| F13 | LOW | **P07 reads the ledger's table directly** (`repository.attempt_state`, `gift_attempts`). This is outside `LedgerApi` and breaks if P03 renames a column or status. | `repository.py:148-154` | Add `LedgerApi.get_attempt` (hand-back problem 4). |
| F14 | LOW | **A test fixture does not match P05.** `FakeCheckout` moves a gift to `processing` with reason `payment_succeeded`, which the real ledger refuses. With P03's real `Ledger` in place of `DbLedger`, `test_events_applied_as_they_happen_move_the_gift_step_by_step` fails with `InvalidInput`. After that one-line fix, all 109 integration tests pass on the real ledger. **Demonstrated.** | `tests/integration/webhooks/fakes.py:595` | Use `processor_accepted` for the `processing` move. Better: run the suite once against the real `Ledger`. |

## Removal experiments

One textual change at a time to `src/giving/webhooks/`, then `tests/integration/webhooks` and `tests/unit/webhooks`
(128 tests) were run.

| # | Protection removed | Result |
|---|---|---|
| M01 | P07's test/live mode check in `receive` | caught (2 tests) |
| M02 | fetched object must be the one named | caught |
| M03 | amount must equal the gift's total | caught |
| M04 | money for a cancelled gift is unmatched | caught |
| M05 | claimed gift must be on this account | caught |
| **M06** | **attempt must belong to this gift** (`apply.py:336-337`) | **all tests still pass** (the ledger's foreign key also guards this; the builder admitted it) |
| M07 | only an open attempt is finished | caught |
| M08 | savepoint around apply | caught |
| M09 | a repeat of a finished event stops | caught |
| M10 | unmatched recorded only once money is taken | caught |
| **M11** | **fee passed to the rate check for card payments only** (`apply.py:391`) | **all tests still pass** (P08's `is_clean` also filters, `reconcile/rate.py:94-102`) |
| M12 | retry rules only for saved charges of schedules | caught |
| M13 | block only on blocking codes | caught |
| M14 | catch-up stops at `retry_later` | caught |
| M15 | correction only on a succeeded gift | caught |
| M16 | a failure moves the gift only through its open attempt | caught |
| M17 | grace never expires | caught |
| M18 | grace ignored | caught |
| M19 | second payment for a succeeded gift is a duplicate | caught |
| **M20** | **`PaymentFacts` only on a move to succeeded** (`apply.py:311`) | **all tests still pass** (`DbLedger` ignores facts on other moves; the real ledger refuses them only for `unknown`/`cancelled`, which P07 never asks for) |
| M21 | catch-up mode/shape filter | caught |
| M22 | `storable` check in `receive` | caught |
| M23 | `processed_at` set only when final | caught |
| M24 | catch-up advisory lock | caught |
| M25 | receipt only after a move to succeeded | caught |
| M26 | dispute reversal only when won | caught |
| M27 | refund reversal for canceled refunds | caught |

Other test notes: M01 is also guarded by P04's `parse_event_body` (`providers/events.py:86-87`), so P07's mode tests
only prove the check against P07's own fake. No test lacks an assertion, and the only `pytest.raises` is narrow. Several
tests assert on spies (`ledger.calls`, `givers.blocked`) as well as on table state. The `givers.blocked` spy does not
apply P02's transition rules, which is how F1 went unseen.

## For the integrator

P07 needs from others:
- **I1:** `POST /hooks/{tenant_id}/{provider_account_id}`; ids through `parse_id` (bad id answers 404); raw bytes;
  a body cap; no CSRF or session middleware; no body logging; a **rate limit per address** (F5); `catch_up(tenant_id)` for
  each active tenant, hourly and at start-up.
- **P04:** `WebhookRejected` for every bad message (holds). A way to tell transient from permanent fetch failures (F2).
  A verify-only binding without a key unseal and audit per request (F5). A defined behaviour when `list_events_since` is
  given an expired cursor. Payments always carry `attempt_reference`. Disputes distinguish an inquiry (F10).
- **P03:** `get_attempt` (F13). The cumulative-adjustment check (F11). The `finish_attempt` and `move_gift` repeat
  semantics P07 relies on hold (all 109 integration tests pass against the real `Ledger`).
- **P06:** wire `Scheduler.record_failure` in place of P07's `_after_recurring_failure` (F1, F6).
- **P02:** `payment_method_by_ref` (hand-back problem 3). Until it exists, payment-method events are ignored and a bank
  account waiting for micro-deposits never becomes active through a webhook.
- **P05:** `complete_checkout` raises `NotFound` for an invisible gift (holds, `checkout/service.py:511`).
- **P08:** `observe_payment_fee` repeat-safe per payment (holds by `changed_at`, `reconcile/rate.py:133`). Count
  `failed` provider events in the self-check (F3).
- **P11:** `enqueue_email` returns `None` on a repeat. A new `AlertCode` for failed events (F3).
- **`package-contracts.md`:** add `TenancyApi.get_settings` and `SchedulerApi` to P07's "May call".

Others need from P07: `WebhookService(...)` as in the hand-back §7, `WEBHOOK_PATH`, and `catch_up`, which takes two
pool connections per call.

## What held up

- Verification runs on the exact raw bytes, before anything else is read. The church comes only from the address.
  Row-level security alone hides another church's account (P07's test factory has no tenant filter).
- A repeat stops at the unique `(tenant_id, event_id)` claim, including three concurrent deliveries. A replay
  re-fetches nothing.
- No body is stored or logged. Log lines carry ids, types, outcomes and class names only. All SQL is parameterised and
  runs inside `tenant_tx`. P07 writes only `provider_events` and the two cursor columns.
- Fetched state is applied, never the message. All 24 + 6 orders of arrival converge.
- Line and branch coverage of `giving.webhooks` is 100% (re-run: 392 statements, 116 branches). 24 of 27 removals
  were caught.
- With P03's real `Ledger` substituted, every P07 integration test passes (after the F14 fixture fix).
