# P05 checkout: fix-phase hand-back

Builder: one Claude session, 2026-12-06, branch `worktree-agent-aec4d88f13895ecae`, reset to
`9433a1f` (the foundations hand-back) before starting; the branch had no work of its own. Not
pushed, merged or rebased; no pull request. Only `src/giving/checkout/`, `tests/unit/checkout/`,
`tests/integration/checkout/` and P05's build notes were changed.

Commits: `70b874e` (the fix), `a7f8bcf` (real-stack tests, schedule changes, every branch),
`439b894` (the set-aside alert proved across days), `a49a0a5` (Stripe marks, note pointer), and
this note.

Test files named below: **UC** `tests/unit/checkout/test_checkout_complete.py`, **UE**
`.../test_checkout_expire.py`, **US** `.../test_checkout_start.py`, **UW**
`.../test_checkout_wording.py`, **UG** `.../test_checkout_change.py`, **IF**
`tests/integration/checkout/test_checkout_flows.py` (the real stack), **IR**
`tests/integration/checkout/test_checkout_repository.py` (the SQL, as `giving_app`).

## 1. The work list

### Findings (reviews/checkout.md)

| Item | Sev | State | Commit | Test (each fails with the protection removed, section 3) |
|---|---|---|---|---|
| F1 money not recorded when saving the method fails | BLOCKER | FIXED: `_complete_payment` records the money (`_record_money`: attempt, gift, receipt) first; `_start_schedule` then stores the customer, saves the method and activates **inside a savepoint**; a refusal (`GivingError` or a database error) is logged by id, alerted (`event_failed`, subject the schedule) and leaves the schedule `pending_setup`; nothing raises | 70b874e | IF `test_the_money_is_recorded_when_the_real_givers_refuse_the_method` (the review's E1 trigger, real P02 refusing: two first pages, two customers); UC `test_the_money_is_recorded_first_when_saving_the_method_is_refused`, `test_a_giver_no_longer_active_still_has_their_first_gift_recorded`, `test_a_method_the_processor_will_not_return_is_alerted_after_the_money` |
| F2 one failing checkout blocks the sweep | HIGH | FIXED: `expire_abandoned(tenant_id, *, at)` reads the lists in one short transaction, then settles each gift or schedule in its own transactions (`_isolated`); a failure is counted in `stuck_items` (`StuckKind.CHECKOUT_EXPIRY`, code from the exception class), set aside after `SET_ASIDE_AFTER_TRIES` with one `item_set_aside` alert; set-aside rows are left out in SQL; a success resolves the item | 70b874e | IF `test_one_stuck_checkout_never_blocks_the_rest` (E2); UE `test_one_failing_checkout_never_stops_the_others`, `test_a_failing_item_is_set_aside_after_its_tries_and_alerted_once`, `test_an_item_that_recovers_is_resolved`, `test_a_failure_rolls_back_only_its_own_item`; IR `test_set_aside_items_are_left_out_of_every_sweep` |
| F3 other method kind refused by the ledger | MEDIUM | FIXED: `_mismatch` returns `METHOD_KIND_DIFFERS`; recorded unmatched (once succeeded) with an alert; the fake ledger now refuses another kind as P03 does | 70b874e | IF `test_a_payment_of_another_kind_is_unmatched_by_the_real_ledger` (E3); UC `test_a_payment_of_another_method_kind_is_unmatched_not_dropped` |
| F4 attempt not durable before the processor | MEDIUM | FIXED: `start(tenant_id, request, *, at)` commits gift/schedule/authorization/attempt, calls `create_checkout` with no transaction open, then names the page and moves the gift in a second transaction. A refusal cancels the start at once (attempt `expired`, gift `cancelled`, schedule cancelled). A crash between is settled by the sweep: it rebuilds the identical request from stored rows and replays it with the same key; if the processor refuses the replay, no page ever reached the giver, so the start is abandoned | 70b874e | US `test_the_attempt_is_committed_before_the_processor_is_asked`, `test_a_page_that_is_not_https_is_never_used`, `test_a_first_gift_refused_by_the_processor_cancels_its_schedule_too`; UE `test_a_crashed_start_is_settled_by_replaying_its_page`, `test_a_crashed_start_whose_replay_is_refused_is_abandoned`, `test_a_crashed_start_paid_meanwhile_is_completed`, the two set-up twins; IF `test_a_crash_after_the_page_was_made_is_settled_by_the_sweep` (E4, the real Fake's idempotency) |
| F5 stored text may differ from shown | MEDIUM | FIXED: `start` renders again and refuses (`Conflict`, `REVIEW_AGAIN`, nothing written) unless `GiftRequest.shown_text_sha256` is its SHA-256; a one-time gift has no text (decision 37) | 70b874e | IF `test_the_text_shown_before_midnight_is_not_stored_after_it` (E6); US `test_the_wording_shown_before_midnight_and_sent_after_is_refused`, `test_a_repeating_gift_without_the_hash_of_its_wording_is_refused`, `test_a_settings_change_after_the_page_was_shown_is_caught` |
| F6 return page amplifier | MEDIUM | FIXED: `complete_from_return` returns `ReturnOutcome`; a succeeded, failed or cancelled gift, or a schedule no longer being set up, makes no processor call and opens no key. I1 still rate-limits it (`RETURN_PAGE_PER_ADDRESS`) | 70b874e | IF `test_a_final_gift_opens_no_key_on_the_return_page` (audit rows counted); UC `test_a_final_gift_opens_no_key_and_asks_the_processor_nothing` |
| F7 set-ups never complete from the return page | LOW | FIXED: `HttpsReturnUrls` appends `?session_id={CHECKOUT_SESSION_ID}`; the set-up page is stored, so the return page completes it from the stored reference (the address's is only a hint, never trusted); `NOT_FINISHED` when nothing is done yet | 70b874e | UC `test_the_return_page_finishes_a_set_up_through_its_stored_page`; UW `test_return_addresses_are_https_on_our_own_site`; IF `test_a_set_up_page_names_its_page_and_activates_on_return` |
| F8 set-ups cancelled without asking | LOW | FIXED: `start` stores the set-up page and account (`SchedulerApi.set_setup_checkout`); the sweep asks the processor about it after the page's hour and cancels only on `expired`, telling the giver (`schedule_cancelled`; P06's `cancel_schedule` does not email a schedule never set up); a page found complete is completed | 70b874e | IF `test_a_set_up_is_cancelled_only_once_the_processor_says_expired`, `test_a_set_up_finished_but_never_reported_is_completed_by_the_sweep`; UE `test_a_set_up_is_cancelled_only_after_the_processor_says_its_page_expired`, `test_a_set_up_finished_but_never_reported_is_completed_not_cancelled` |
| F9 unmatched non-succeeded payments | LOW | FIXED: recorded only once `succeeded`; subject the returned `UnmatchedPaymentId` (gap 17) | 70b874e | UC `test_a_misfit_payment_is_recorded_only_once_it_has_succeeded`, `test_a_second_payment_for_a_paid_gift_is_unmatched_and_alerted` |
| F10 Unicode categories in names | LOW | FIXED: `rules.REFUSED_CHARACTERS` (`Cc`, `Cf`, `Zl`, `Zp`) in names and addresses, and in every line of the wording | 70b874e | US `test_names_with_breaks_or_direction_marks_are_refused`; UW `test_wording_refuses_breaks_and_direction_marks_in_any_name` |
| F11 one long sweep transaction | LOW | FIXED by F2 (per item); and the sweep reads the processor between its transactions (R5) | 70b874e | UE `test_the_sweep_reads_the_processor_with_no_transaction_open` |
| F12 `ready_schedules` starves | LOW | FIXED: SQL keeps only a method of the schedule's own kind and leaves set-aside rows out; activation refuses (`Conflict`) another kind, so such a row is counted and set aside, never retried for ever | 70b874e | IR `test_a_schedule_whose_method_is_of_another_kind_is_never_ready`; UE `test_a_ready_schedule_with_a_method_of_another_kind_is_counted_not_activated` |
| F13 failed first payment activates the schedule | LOW | FIXED: only on `succeeded`/`processing` (`TAKEN`) | 70b874e | UC `test_a_failed_first_payment_never_starts_the_schedule`, `test_a_first_bank_gift_on_its_way_starts_the_schedule` |
| F14 `Completed.already` | LOW | FIXED: true exactly when this call changed nothing | 70b874e | UC `test_a_bank_gift_is_on_its_way_then_received` (processing then succeeded is `already=False`), the order tests |

### Gaps and decisions

| Item | State | Test |
|---|---|---|
| Gap 10 mandate | FIXED: a bank method with no mandate is saved with `CheckoutResult.mandate_ref` | IF `test_a_bank_method_without_a_mandate_takes_the_checkouts` (Stripe's shape, real P02); UC `test_a_bank_method_takes_the_checkouts_mandate` |
| Gap 11 / D33 method not ready | FIXED: `InvalidInput(METHOD_NOT_READY)` (plain words), nothing written, never activated, payment and set-up | UC `test_a_method_not_ready_is_refused_plainly_and_nothing_changes`, `test_a_set_up_completion_refuses_a_method_not_ready` |
| Gap 12 `fetch_payment_method` | FIXED: the made-up event is gone | UC `test_a_first_gift_now_saves_the_method_and_activates_the_schedule` |
| Gap 15 `provider_for_account` with the page's account | FIXED (set-up completion, return page, sweep) | UC/UE set-up tests |
| Gap 18 `GIFT_CANCELLED` | FIXED | UC `test_a_payment_for_a_cancelled_gift_is_unmatched` |
| Gap 20 / D5 one customer per giver | PARTLY: `start` takes `LockName.CUSTOMER` (`lock_text_for_ref(..., giver_id)`) and reads the customer again under it before building the page. **Not fixed: P05 cannot create the customer before the page**, because `PaymentProvider` has no way to (shared problem 2). Two first pages of a new giver still make two customers; F1's path now records the money and alerts. | US `test_the_givers_customer_is_read_under_the_givers_lock`, `test_a_customer_stored_by_another_tab_is_used_for_the_next_page`; IR `test_one_start_per_giver_at_a_time` |
| Gap 23 schedule changes | FIXED: `authorization_text_for_change`, `record_change_authorization` (render again, refuse a different hash, record for the schedule and the change's method); every value checked on the server (method of this giver and active, kind offered, limits, today's covered fee, a start date from today within a year with the anchors the P05 rule gives) | UG (16 tests) |
| Gap 25 attempts through the ledger | FIXED: `get_attempt`/`latest_attempt`; the table read is removed | all completion tests |
| Gap 90 semimonthly anchors | FIXED (already the rule; the docstring now says so) and proved against P06's own calendar | UW `test_the_start_date_is_a_due_date_of_the_rule_p06_charges_by` |
| D6 amount equals the total | FIXED (unmatched `amount_differs`) | UC `test_a_payment_that_does_not_fit_the_gift_never_changes_it` |
| D37 one-time bank wording | DONE: none of ours; the processor's mandate is shown (documented in `wording.CHANGE_WORDING_VERSIONS`); flagged for the attorney | US `test_a_one_time_gift_has_no_authorization_box` |
| D38 card wording | DONE, DRAFT: new version `draft-2026-12-06.recurring-card`: "it may try the charge up to three more times, within 10 days of the date it was due". **The brief says "over five days"; the rules are 1, 3 and 5 days after each failure, capped at 10 days after the due date (`RETRY_RULES`, `RETRY_EXPIRES_AFTER`), so "five days" would be untrue. Lead to confirm.** | UW `test_the_card_wording_says_exactly_what_was_agreed` |
| `succeeded_at` from the processor | FIXED: a success without `PaymentState.succeeded_at` raises `ProviderError` before any write (P07 retries). A move to `processing` passes the payment's own `created_at` in the required field, which the ledger reads only on a move to `succeeded`; never our clock | UC `test_the_payment_facts_are_the_processors`, `test_a_success_without_the_processors_time_is_not_recorded` |
| Decision 7 | DONE: a payment that fails after it was `processing` is left to `SchedulerApi.record_failure` (P07) | UC `test_a_later_failure_of_money_on_its_way_is_left_to_the_scheduler` |

### FIX-PHASE markers

Both `# FIX-PHASE(checkout)` markers in `src/giving/checkout/service.py` (the class; the
`PaymentFacts`) are done and removed, with the two `# CONTRACT GAP:` work-arounds.

### Removals that survived the review, now closed

| Review # | Now |
|---|---|
| R1 lock | Behavioural test with two real transactions: IF `test_two_completions_at_once_run_one_after_the_other` (the lock is now `LockName.CHECKOUT` per church, `lock_text_for_ref`) |
| R3, R4 payment-mode check on a gift's page | **Deleted as redundant**: the page must name the gift's id, and a gift id is never a schedule id; a page in the wrong mode then fails on its reference. The set-up side keeps its mode check, tested (UE `test_a_set_up_page_naming_another_schedule_is_never_applied`, UC `test_the_return_page_never_applies_a_set_up_page_of_another_schedule`) |
| R5 only created/pending cancelled | Now "only a gift that may still move to cancelled" (a failed gift whose page expires is cancelled; money on its way never is): UC `test_an_expired_page_never_cancels_money_on_its_way`, `test_a_failed_gift_whose_page_expires_is_cancelled` |
| R9 first gift `due_date = start_date` | **Deleted as redundant**: P03 refuses any gift but the one due on the start date while a schedule is being set up, and only such schedules are asked |
| R11 open checkouts `g.status` | IR `test_only_gifts_waiting_on_a_page_are_open_checkouts`; UE `test_a_gift_not_waiting_on_a_page_is_not_swept` |
| R12 alert only when new | With the real outbox, which keys by day: IF `test_an_unmatched_payment_is_alerted_once_whatever_the_day` |
| R14 attempt finished only on a legal move | UC `test_return_then_webhook_gives_one_gift` (and the Hypothesis order test) against the stricter fake ledger |

### New contract members assigned to P05

All implemented: `start(tenant_id, ...)`, `expire_abandoned(tenant_id, ...)`,
`complete_from_return -> ReturnOutcome`, `GiftRequest.shown_text_sha256`,
`authorization_text_for_change`, `record_change_authorization`. `CheckoutService` is checked
against `CheckoutApi` by mypy (`service._conforms`).

## 2. How the tests reach the real neighbours (R6)

`tests/integration/checkout/support.py` builds `CheckoutService` from `build_real_stack`'s real
packages **with the pool** (the shared stack builds it without one; shared problem 1). Three
contract members P05 calls are not built yet by the neighbours fixed at the same time:
`LedgerApi.get_attempt`/`latest_attempt` and `record_unmatched_payment` returning the id (P03),
and `PaymentState.succeeded_at` from `FakeProvider.fetch_payment` (P04). `interim_neighbours`
adds exactly those, from the contract docstrings, on the real classes. Each real-stack test
that needs them has a twin on the untouched stack marked `xfail(strict=True)`
(`NEEDS_NEIGHBOURS`: the start-to-success flow, F1, the sweep); the integrator removes the mark
after the merge. Starting a gift needs none of them and runs on the untouched stack
(`test_start_on_the_untouched_stack`).

The unit fakes (`tests/unit/checkout/fakes.py`) now enforce the rules the review listed as
missing: P02's two `save_payment_method` refusals; P03's method-kind freeze, amount check,
reason pairing (the real `ledger.machine.check_reason`), "a success by a succeeded attempt",
no payment on a cancel; P06 cancelling idempotently and queuing the confirmation itself; the
processor replaying a key only for the identical request; and real rollback of the fakes' rows
when a transaction or savepoint raises.

## 3. Proofs by removal (R7)

Script: `/tmp/claude-0/s/782697927357/scratchpad/fix-checkout/remove.py`. It copies `giving/`
to the scratch folder, checks the named tests pass, makes one textual change, runs them, and
restores the file. **48 of 48 caught** (the first run had one survivor, "set-aside alerted
once", hidden by the outbox's per-day key; the test now sweeps once a day, `439b894`).

R1 completion lock (real transactions); F1 money before the method (moved after); F1 refusal
caught; F1 savepoint; F1 alert; F2 item isolated; F2 set-aside alerted once; F2 troubled item
counted; F2 set-aside rows left out (SQL); F3 method kind; F4 processor asked outside the
transaction; F4 refused page abandons; F4 replay with the same key; F4 refused replay abandons;
F5 at start; F5 for a change; F6 no call for a final gift; F7 success address; F7 set-up only
through its stored page; F8 asked before cancelling; F8 giver told; F9 only once succeeded;
F10 categories; F12 kind (SQL); F12 kind refused on activation; F13 taken only; F14 `already`;
gap 10 mandate; gap 11 payment; gap 11 set-up; gap 17 subject; gap 18 cancelled; decision 1
processor's time; decision 5 customer read under the lock; decision 5 lock taken; decision 7
late failure; R5 cancellable only; R11 status (SQL); R12 alert only when new; R14 legal move;
sweep "settled since listed"; sweep set-up mode; change: method of this giver; change: today's
fee; change: anchors; change: limits; one-time customer savepoint; card wording (D38).

## 4. Shared problems (not edited; who must act)

1. **The wiring must pass `pool=`** to `CheckoutService` (`docs/dev/package-contracts.md`
   wiring map, `tests/fixtures/real_stack.py`). Without it `start` and `expire_abandoned`
   raise `ConfigError`; `complete_checkout` and the return page work. Integrator (and whoever
   owns the fixtures).
2. **`PaymentProvider` cannot create a customer** (no `create_customer`, and
   `CheckoutRedirect` has no `customer_ref`), so decision 5's "one processor customer per
   giver, created under a lock before the hosted page" is not possible through the contract.
   P04 contract: add `create_customer(*, idempotency_key)` (key from the giver id), then P05
   creates it under `LockName.CUSTOMER` in `start`'s first step. Until then the F1 path
   records the money and alerts.
3. **No alert code for "a repeating gift could not be started after its first payment"**.
   P05 uses `AlertCode.EVENT_FAILED` (subject the schedule id). Suggest
   `SCHEDULE_NOT_STARTED` with its own words (P11).
4. **`ready_church` makes the officer with a placeholder sealed identity**, so the real outbox
   raises `SealedValueDoesNotOpen` for any officer alert on the real stack. P05's support seals
   a real identity for that officer. Tenancy/fixtures (its FIX-PHASE note; `invite_user`).
5. **Interim neighbour members** (section 2): P03 `get_attempt`, `latest_attempt`,
   `record_unmatched_payment -> UnmatchedPaymentId | None`; P04 `PaymentState.succeeded_at`
   in the Fake, and the Fake's `PaymentMethodState.mandate_ref = None` like Stripe (P05's
   test patches that one case).
6. **A change's wording has no giver's name**: `authorization_text_for_change` is given none
   and P05 may not open identity, so it reads "I give <church> permission..." with its own
   wording versions (`CHANGE_WORDING_VERSIONS`). Attorney to confirm, or the contract adds the
   name from I1's signed-in giver.
7. `ScheduleChange.authorization_id` must be filled before the authorization exists; P05
   ignores it when rendering and recording (documented). A later contract could split it.
8. D38 wording versus the brief (section 1): lead to confirm.
9. CHANGELOG (shared file, not edited). Suggested entry: "Checkout records a payment before
   saving the giver's method and alerts the officers if the method cannot be saved; starting a
   gift no longer holds a database transaction open while the processor is asked; the hourly
   sweep handles each page separately and sets aside one that keeps failing; repeating gifts
   refuse wording that differs from what the giver was shown."

## 5. What other packages must now know

* **I1**: `start(tenant_id, request, at=)` opens its own transactions; send the redirect only
  after it returns. Post back `shown_text_sha256` (SHA-256 of the exact text shown) for a
  repeating gift; on `Conflict` show `REVIEW_AGAIN` and the new text. On the return page show
  thanks only for `ReturnOutcome.COMPLETED`; rate-limit it first. Show `METHOD_NOT_READY`'s
  words when a completion raises it. Run `expire_abandoned(tid, at=)` per church
  (`churches_for_jobs(charging=False)`) at least hourly, outside any transaction. For a
  schedule change: `authorization_text_for_change` → show → `record_change_authorization`
  with the hash → `SchedulerApi.change_schedule` with the returned id.
* **P07**: `complete_checkout` may raise `InvalidInput(METHOD_NOT_READY)` (final; alert) and
  `ProviderError` when a success has no processor time (retry). It never raises once money is
  recorded. It still fetches the payment and method inside P07's transaction (the signature
  takes the connection; R5 holds for `start` and the sweep). `NOT_READY_GRACE`'s comment
  ("rows committed before the processor is asked") is now true.
* **P06**: P05 no longer queues `schedule_confirmation` (P06's `activate_schedule` does), and
  queues `schedule_cancelled` itself for an expired set-up page (P06's `cancel_schedule`
  emails only a schedule that was set up).
* **P11**: officer alerts from P05: `unmatched_payment` (subject the unmatched payment id),
  `event_failed` (subject a schedule id), `item_set_aside` (subject a gift or schedule id).

## 6. Wiring

```python
checkout = CheckoutService(
    tenancy=tenancy, givers=givers, ledger=ledger, scheduler=scheduler, reconcile=reconciler,
    providers=factory, enqueue_email=enqueue_email, vault=vault,
    return_urls=HttpsReturnUrls(config.public_base_url), reads=PgCheckoutReads(),
    pool=pool,  # new: start and expire_abandoned open their own transactions
)
```

`stuck=` defaults to `giving.db.stuck.stuck_items`; `transactions=` is for tests.

## 7. Check results

`bash scripts/check.sh` at `a49a0a5`, on a freshly made PostgreSQL 16 cluster (port 55505):
ruff, ruff format, mypy --strict (116 files), bandit: clean; pip-audit: no known
vulnerabilities; **3482 passed, 3 xfailed** (the three `NEEDS_NEIGHBOURS` twins); coverage
**100% line and branch** (9701 statements, 2326 branches); core/ and db/ alone 100%. "All
checks passed." `checkout/` alone is 100% from its own tests. No `# pragma`, no new dependency.

(An earlier run on a reused cluster missed one line of `db/bootstrap.py`, the `create role`
taken only when the roles do not exist yet; a fresh cluster covers it.)
