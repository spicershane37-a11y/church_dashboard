# P07 Webhooks: fix-phase hand-back

Builder: the P07 fix session, 2026-12-06, branch `worktree-agent-aaac92f539f3a0138` (cut from
`9433a1f`; not pushed, no pull request). Work list: `fix-phase-brief-per-package.md` section
P07, `DECISIONS-AFTER-REVIEW.md` (R1, R2, R4, R5; items 1, 6, 7, 31, 32), `reviews/webhooks.md`,
`contract-gaps.md` items 13, 16, 17, 18, 21, 22, 25 and X5 to X11.

Commits: `19d39cb` (the fixes and their tests), `64d3f2d` (real-stack tests), `182bdf8` (two
redundant protections removed, the re-lock proved), and this note.

## 1. What changed

- **`service.py`**: `receive` works in the order decision 32 and R5 ask for. First
  transaction: `verifier_for_account` and the signature on the raw bytes (no key opened,
  nothing audited), the shape check, the mode check against the account's own `mode` column,
  then the claim. An event of a kind we do not act on (`OTHER`, `PAYOUT`) is finished
  `skipped` there without fetching and without opening the key (decision 31). Only then is
  the account bound to act (`provider_for_account`, which audits). Every refusal raises out
  of the transaction. The fetch runs with no transaction open; a second transaction re-locks
  the event row, stops if another delivery finished it, and applies inside a savepoint. When
  the applier needs one more object it raises `NeedsFetch`; the try is rolled back, the object
  is fetched, and the applier runs again (review F8).
  Outcomes: `ObjectGone` is `failed` at once; any other `ProviderError` is `retry_later`; the
  `EVENT_SET_ASIDE_AFTER_TRIES`-th wait is `failed`; every `failed` queues an `EVENT_FAILED`
  officer alert in the same transaction (F2, F3).
  `catch_up` visits only non-pending accounts and isolates each one. An account that cannot be
  opened or listed is counted in `stuck_items` (`StuckKind.PROVIDER_EVENT`, subject the account
  id) and alerted once with `ITEM_SET_ASIDE` when it is set aside. It is resolved when it works
  again (F4). `CursorExpired` resets the cursor, alerts and reads again. An event that cannot
  be recorded is passed over with an alert and no longer pins the cursor.
- **`apply.py`**: makes no processor call. `_after_recurring_failure` and its retry rule are
  deleted. A move to `failed` calls `SchedulerApi.record_failure` in its own savepoint; a
  refusal there is alerted and never undoes the move (F1, F6, decision 7). Attempts are read
  with `LedgerApi.get_attempt` (F13). One rule, `_cannot_take`, applies to every gift however
  it was found: cancelled is `GIFT_CANCELLED`, another `payment_ref` in any status is
  `DUPLICATE_PAYMENT`, another method kind is `METHOD_KIND_DIFFERS`, another amount is
  `AMOUNT_DIFFERS` (gaps 16, 18; decisions 5, 6). Unmatched payments are recorded only when
  `succeeded`, and alerted with the returned row id as subject (gap 17). A late success while
  an attempt of the gift is open is unmatched (F9). A dispute is booked only when
  `funds_withdrawn` (F10). A return the ledger refuses is alerted and the gift stays (F11).
  `PaymentFacts.succeeded_at` is the processor's own time, with no fallback; a succeeded
  payment without it fails the event with an alert (decision 1). Payment-method events go
  through `payment_method_by_ref`. An unusable method is blocked and its schedules are blocked
  (`block_schedules_using`). A bank account the processor has verified becomes `active`. A
  removed or blocked method is left alone (gap 13).
- **`repository.py`**: `attempt_state` (a read of the ledger's table) is gone. New:
  `lock_event`, `account_mode`. `accounts` now lists non-pending accounts only. `skipped` is a
  final outcome.
- **`WebhookService(..., scheduler=, stuck=)`**: see shared problem 1.
- **Tests**: P07's own world now runs on **P03's real `Ledger`, P02's real `Givers`, P06's
  real `Scheduler` and P01's real `Tenancy`**. Only the members their fixes add are stood in,
  exactly as the contracts state them (`ContractLedger`, `ContractGivers` in
  `tests/integration/webhooks/fakes.py`). `SpyReconcile` refuses non-card payments, and
  `FakeCheckout` uses the reasons the real ledger accepts (F14). The old `DbLedger`,
  `SpyGivers` and `SpyTenancy` are gone. There is a new `test_webhooks_after_review.py`, and
  `test_webhooks_real_stack.py` runs on `build_real_stack`.

## 2. The work list

| Item | Sev | Status | Commit | Test(s) |
|---|---|---|---|---|
| F1 late blocking failure on a removed method rolls back the gift | HIGH | FIXED | 19d39cb | `test_a_blocking_failure_after_the_giver_removed_the_method_still_fails_the_gift`, `test_a_refusal_by_the_retry_rules_is_alerted_and_never_undoes_the_gifts_move`; real stack `test_a_recurring_bank_debit_that_closes_the_account_days_later_blocks_the_schedule` (xfail) |
| F2 one unanswerable event pins catch-up | HIGH | FIXED | 19d39cb | `test_an_object_the_processor_no_longer_has_fails_at_once_and_catch_up_moves_on`, `test_an_event_that_keeps_waiting_is_set_aside_after_its_tries`, `test_an_event_still_waiting_after_its_tries_is_failed_and_alerted`, `test_an_expired_cursor_is_reset_read_again_and_alerted`, `test_an_event_id_too_long_to_keep_is_passed_over_and_alerted` |
| F3 `failed` is silent | HIGH | FIXED | 19d39cb | `test_a_failed_event_alerts_the_officers_once`, `test_an_object_the_processor_no_longer_has_fails_at_once_and_alerts` |
| F4 one account stops catch-up of all | MED | FIXED | 19d39cb | `test_an_account_that_cannot_be_opened_does_not_stop_the_others`, `test_an_account_that_keeps_failing_is_set_aside_and_alerted_once`, `test_every_account_of_the_church_is_caught_up_and_a_failing_one_does_not_stop_the_rest`, `test_a_pending_account_is_not_visited` |
| F5 unsigned posts open keys and write audit rows | MED | FIXED (P07's part) | 19d39cb | `test_an_event_that_fails_verification_is_refused_and_not_recorded` (no key opened), `test_an_event_we_do_not_act_on_is_recorded_skipped_without_opening_the_key`, `test_a_verified_event_opens_the_key_once_to_act`; real stack `test_unsigned_posts_open_no_key_and_write_no_audit_entry` (xfail: P04). Rate limits are I1's. |
| F6 divergent retry rules | MED | FIXED: `_after_recurring_failure` deleted | 19d39cb | `test_the_retry_rules_are_the_schedulers_alone`, `test_a_bank_debit_that_fails_later_is_scheduled_for_its_retry`, `test_a_failure_that_closes_the_account_blocks_the_method_and_its_schedule` (real `Scheduler`) |
| F7 note correction | MED | FIXED (here) | this note | Section 6 below |
| F8 transaction across HTTP | MED | FIXED for P07's own calls; see shared problem 5 for P05's | 19d39cb, 182bdf8 | `test_nothing_is_locked_while_the_processor_is_asked`, `test_an_event_finished_by_another_delivery_while_we_fetched_is_not_applied_again`, `test_the_applier_asks_for_what_it_has_not_been_given` |
| F9 late success of a finished attempt | LOW | FIXED | 19d39cb, 182bdf8 | `test_a_late_success_of_an_old_attempt_while_another_is_open_is_unmatched`, `test_a_late_success_of_the_only_attempt_still_succeeds_the_gift` |
| F10 dispute inquiries | LOW | FIXED | 19d39cb | `test_a_dispute_that_took_no_money_is_not_booked[inquiry, prevented]` |
| F11 full return after a partial refund | LOW | FIXED (record what can be, alert the rest) | 19d39cb | `test_a_return_after_a_partial_refund_is_alerted_and_the_gift_stays` |
| F12 404/400 oracle | LOW | Nothing for P07 (I1 answers identical bodies) | n/a | n/a |
| F13 reads `gift_attempts` directly | LOW | FIXED: `LedgerApi.get_attempt` | 19d39cb | `test_the_package_writes_only_its_own_tables`, all payment tests |
| F14 fixture uses the wrong reason | LOW | FIXED; tests run on the real `Ledger` | 19d39cb | every integration test |
| Gap 13 payment-method events | | FIXED | 19d39cb | `test_a_method_the_processor_can_no_longer_use_is_blocked_with_its_schedules`, `test_a_removed_method_reported_detached_changes_nothing`, `test_a_bank_account_the_processor_has_verified_becomes_active`, `test_a_method_we_do_not_hold_is_ignored` |
| Gap 16 one unmatched rule | | FIXED | 19d39cb | `test_one_rule_says_which_payment_a_gift_cannot_take`, `test_an_unmatched_payment_is_recorded_only_once_it_has_taken_money` |
| Gap 17 alert subject = returned id | | FIXED | 19d39cb | `test_a_second_payment_for_one_gift_is_unmatched_and_the_officers_are_told` |
| Gap 18 `GIFT_CANCELLED` | | FIXED | 19d39cb | `test_money_for_a_cancelled_gift_is_unmatched` |
| Gap 21 (c) refusals raise inside the transaction | | FIXED | 19d39cb | the verification tests (nothing is written before any refusal) |
| Gap 22 (c) `record_failure`, (d) `scheduler=` | | FIXED (see shared problem 1) | 19d39cb | as F1/F6 |
| Gap 25 `get_attempt` | | FIXED | 19d39cb | as F13 |
| D1 `succeeded_at`, no fallback | | FIXED | 19d39cb | `test_a_succeeded_payment_without_its_time_is_refused_not_guessed`; real stack one-time gift (xfail) |
| D6 amount check for gifts found by `payment_ref` | | FIXED | 19d39cb | `test_a_known_payment_of_another_amount_is_unmatched` |
| D31 `skipped` | | FIXED | 19d39cb | `test_payouts_and_objects_without_an_id_are_skipped_without_a_fetch`, `test_an_event_with_no_object_id_is_skipped`; real stack (xfail: P04) |
| X5 to X11 | | FIXED as items 11, 13, 16, 17, 21, 22 above. X10: P05's `InvalidInput` now ends `failed` **with an alert** (R1), never silent. | | |
| `FIX-PHASE(webhooks)` markers (2, `apply.py`) | | REMOVED; none remain | 19d39cb | `grep -rn "FIX-PHASE(webhooks)"` finds nothing |
| Survived removals M06, M11, M20 | | CLOSED | 19d39cb | `test_another_gifts_attempt_is_never_touched`, `test_a_bank_payments_fee_never_goes_to_the_card_rate_check`, `test_a_retry_after_a_failure_we_applied_can_still_succeed` |

## 3. Proofs by removal (R7)

Script: `scratchpad/fix-webhooks/mut/run.py` (outside the repository). It copies `giving/`,
makes one textual change in `src/giving/webhooks/`, runs the named tests against the
throwaway PostgreSQL on port 55507, and restores the file. The unchanged copy passed the
same 57 tests. **All 39 removals were caught:**

verify before the key is opened; a repeat opens no key (bound only after the claim); skipped
kinds are not fetched; a skipped event opens no key; the mode check in `receive`; fetch with no
transaction open (F8); `ObjectGone` is final at once; tries are bounded; a failed event is
alerted; each account isolated; set aside alerted once; a recovered account is resolved;
`CursorExpired` resets; an unrecordable event is passed over; pending accounts not visited; the
alert subject fits the de-duplication key; the retry rules in their own savepoint; a refusal of
the retry rules never undoes the gift; the scheduler owns the retry rules; built without a
scheduler, alerted; F9 late success while another attempt is open; F9 the only attempt still
succeeds; F10 no money withdrawn, no dispute; F11 a refused return keeps the gift; D6 one rule
for a gift found by its payment; gap 16 duplicate whatever the status; gap 18 cancelled
reason; D5 another method kind; gap 17 subject is the row id; D1 no stand-in time; gap 13
(unusable blocked, schedules blocked too, removed or blocked left alone, verified becomes
active, unverified stays waiting); M06; M11; M20; the re-lock finds an event another delivery
finished.

The first run had four survivors:

- An early read of the event's outcome before binding. The claim already answers a repeat
  before the key is opened, so the read was redundant and is **deleted** (`182bdf8`).
- The late-success rule compared attempt ids. An open attempt is enough, so the comparison
  is **deleted** (`182bdf8`).
- M20's first mutation was too weak. The exact removal (facts on every move) is caught.
- The re-lock check was only covered by a timing-dependent thread test. It now has a
  deterministic test.

**Not provable by removal:** "a refusal raises inside the transaction". Nothing is written
before any refusal (the first proof above shows no key is opened), so returning instead of
raising changes nothing that can be seen. It stays as a guard for later edits.

## 4. Shared problems (not edited; who must act)

1. **`tests/fixtures/real_stack.py` builds `WebhookService` without `scheduler=`** (the wiring
   map has it). I could not make `scheduler` required without breaking every real-stack test,
   so it defaults to `None`. Built without it, a late failure or an unusable method is
   **alerted** (`EVENT_FAILED`) and never handled by rules of P07's own. **Integrator:** pass
   `scheduler=scheduler` in `build_real_stack`, then make the parameter required.
2. **`ready_church` makes an officer whose sealed email the real `Outbox` cannot open**
   (`insert_user` uses `fake_sealed`). Every officer alert through the real stack raises
   `SealedValueDoesNotOpen`. I demonstrated this with a direct `outbox(OFFICER_ALERT, OFFICERS)`
   call. This blocks any real-stack test of an alert, for every package. **Tenancy or the
   integrator** (the `FIX-PHASE(tenancy)` in `ready_church`): make the officer through
   `invite_user`, or seal the address with the stack's vault.
3. **`contracts.ledger.record_adjustment` does not state the cumulative rule.** F11 and the
   brief say the ledger refuses refunds, disputes and returns that together exceed the gift.
   The docstring checks only one adjustment against the total. `ContractLedger` implements the
   cumulative rule; P03 must, and the docstring should say it.
4. **P05's `complete_checkout` calls the processor** (`fetch_payment`,
   `fetch_payment_method`) inside the caller's transaction, so a checkout event still holds
   P07's apply transaction across HTTP. `CheckoutApi.complete_checkout(conn, result, at)` has
   no way to receive what P07 has already fetched. **Contracts and P05:** let it take the
   fetched payment and method, or split it into fetch and apply.
5. **`StuckKind` has no kind for "an account's catch-up".** P07 uses `PROVIDER_EVENT` with the
   account id as subject. A `PROVIDER_ACCOUNT` (or `EVENTS_CATCH_UP`) kind would be clearer.
6. **No `AlertCode` names "catch-up lost its place" or "an event we cannot record".** P07 uses
   `EVENT_FAILED` with the account id as subject. **Contracts:** add a code, or document this.
7. **`EVENT_FAILED`'s subject.** The contract says it is the event id. An officer alert's
   de-duplication part must match `[A-Za-z0-9_.-]{1,64}`, so for an event id that does not fit,
   P07 uses its `provider_events` row id; the alert itself can never fail. The contract text
   should say so.
8. **A failed gift that carries a `payment_ref` cannot take a retry's payment.** The ledger
   contract refuses "another payment while the gift has one, whatever its status", and gap 16
   makes it a duplicate. P07 never puts a payment on a failed or processing gift. P05 may pass
   `PaymentFacts` on a move to `processing` (the reduced `FakeCheckout` no longer does). A
   recurring first gift by bank that fails and is retried by P06 would then be refused.
   **P03, P05 and P06** must agree that facts go only with `succeeded`, or that a failed gift's
   `payment_ref` is cleared.
9. **`DisputeState.funds_withdrawn` defaults to `True`.** P04 must set it `False` for inquiries
   and prevented disputes, or P07 books them.

## 5. What other packages must now know

- **P06:** `record_failure` is called after **every** move to `failed` through an attempt,
  one-time gifts included, and the scheduler decides. P07 queues `gift_failed` first, so a
  one-time gift's giver is told; P06's own `gift_failed` for the same attempt is then
  de-duplicated. P07 also wraps the call in a savepoint, so P06's savepoint is a second line,
  not the only one. `block_schedules_using` is called for a method the processor reports
  unusable.
- **P03:** P07 calls `get_attempt` and `latest_attempt`, and uses `record_unmatched_payment`'s
  returned id. It relies on `move_gift`'s documented refusals and on `record_adjustment`
  refusing an excess with `Conflict`.
- **P02:** `payment_method_by_ref` (contract). P07 asks for `blocked` only from `active` or
  `pending_verification`, and for `active` only from `pending_verification`.
- **P04:** `verifier_for_account` (no key, no audit), `ObjectGone` for an object it does not
  have (the Fake raises `ProviderError` today), `CursorExpired`, `succeeded_at` on every
  succeeded payment, and `funds_withdrawn`.
- **P08:** count `provider_events` with outcome `failed`, and `stuck_items` of kind
  `provider_event`, in the self-check. `observe_payment_fee` receives card payments only.
- **P11:** officer alerts from P07: `event_failed` (subject the event id, its row id, or for
  catch-up the account id), `item_set_aside` (the account id), and `unmatched_payment` (the
  unmatched row id).
- **I1:** `WebhookService(..., scheduler=scheduler)`. Run `catch_up(tid)` for
  `churches_for_jobs(charging=False)`. It holds the lock connection plus one `tenant_tx` at a
  time. `receive` now uses two short transactions with the fetch between them (more if the
  applier needs a second object). Rate limits and identical 400/404 bodies are I1's (F5, F12).

## 6. Correction to the Phase 1 note (F7)

`webhooks.md` §3 problem 2 says "`SchedulerApi.block_schedules_using`" is missing. That is
wrong: it was in the contract and built. The real gap was P07's "May call" list and the
unwired `Scheduler.record_failure`. Both are now fixed: the list includes `SchedulerApi`, and
P07 calls `record_failure` and `block_schedules_using`.

## 7. Check results

The package on its own (`pytest tests/unit/webhooks tests/integration/webhooks
--cov=giving.webhooks --cov-branch`): 177 passed, 5 xfailed. Line and branch coverage of
`giving.webhooks` is **100%**. The one real-stack test that needs no pending fix (catch-up on
the real factory and FakeProvider) passes. The five xfails fail today for the reasons their
marks give. With the four missing members stood in by their contracts, the recurring
late-failure test passed end to end on the real ledger, givers, scheduler, notify and
FakeProvider (a scratch run, not committed).

`bash scripts/check.sh` at the end, on a fresh throwaway PostgreSQL 16 cluster (port 55507):
ruff and ruff format were clean, and mypy --strict reported no issues in 116 files. bandit
was clean, and pip-audit found no known vulnerabilities. pytest: **3424 passed, 5 xfailed**
(all five are P07's real-stack tests, waiting for the neighbours named above). Coverage was
**100% line and branch** (9535 statements, 2266 branches), and core/ and db/ alone were 100%.
"All checks passed."

An earlier run on a reused cluster showed `db/bootstrap.py:38` (`create role`) uncovered,
only because the roles were left over from a previous run. On a fresh cluster it is covered.
