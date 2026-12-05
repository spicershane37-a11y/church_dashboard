# Fix phase: P03 ledger, hand-back

Builder: the P03 fix session, 2026-12-06, on its own worktree branch (not pushed, no pull
request). Work list: `fix-phase-brief-per-package.md` section P03. Binding:
`DECISIONS-AFTER-REVIEW.md`. Review answered: `reviews/ledger.md`.

Code: `src/giving/ledger/` only. Tests: `tests/{unit,integration,property}/ledger/`,
`tests/tenancy/ledger/`. One build-note correction in `ledger.md` (L6). No shared file was
edited.

## 1. The work list, item by item

### Findings

| Item | Result | Where, and the test |
|---|---|---|
| H1 HIGH card dated by our clock | FIXED | `_move` takes `gifts.succeeded_at` and `effective_date_for(..., payment.succeeded_at, ...)` from the processor; the event keeps `at` (when we recorded it). `succeeded_at` missing or naive is `InvalidInput`. Tests: `test_a_card_gift_is_dated_by_when_the_processor_took_it_not_when_we_heard` (23:58 on 31 Dec in New York, heard at 00:05: dated 2026-12-31), `test_a_bank_gift_is_dated_by_when_the_debit_began_and_keeps_the_processors_time`, `test_success_needs_the_processors_time_of_success` (`test_ledger_review_fixes.py`). |
| M1 MEDIUM another payment, same status | FIXED | `_other_live_payment` runs **before** the "already there" return: a payment other than the gift's live one is `Conflict` whatever the move. A gift's payment is *spent* (so a retry may bring a new one) once the gift is `failed`, or once an attempt that carried it ended `failed`/`not_sent`/`expired`. Tests: `test_another_payment_is_refused_even_when_the_status_would_not_change` (succeeded and processing), `test_a_payment_spent_by_a_failed_attempt_gives_way_to_the_retrys`, `test_a_pending_gifts_live_payment_is_not_replaced`, `test_a_retry_after_failure_records_the_new_payment`, `test_a_second_payment_for_a_gift_in_flight_is_refused` (`test_ledger_gifts.py`). |
| M2 MEDIUM second attempt after money | FIXED (code only, as the brief says: no schema change) | `start_attempt` refuses while any attempt `succeeded`, or carries a payment and is not `failed`/`not_sent`/`expired` (so `requires_action` with a payment blocks, per the contract). Tests: `test_no_new_attempt_after_one_that_took_or_may_take_the_money`, `test_an_attempt_that_ended_without_money_allows_the_next`, concurrency `test_an_attempt_succeeding_while_another_worker_starts_one_is_never_doubled`. |
| M3 MEDIUM moves not tied to attempts | FIXED | `_check_attempts`: `succeeded` only with an attempt that is `succeeded`/`processing` and no other attempt open; an attempt that took money moves its gift nowhere else; no move to `failed`/`cancelled` while any attempt is open. `person_decided` is refused in `move_gift`; only the new `settle_unknown` writes it (gap 82). Tests: `test_money_is_taken_only_through_an_attempt_that_took_it`, `test_an_attempt_that_took_or_is_taking_the_money_moves_its_gift_to_success`, `test_no_success_while_an_attempt_is_still_open`, `test_a_gift_does_not_fail_or_stop_while_an_attempt_may_take_money`, `test_an_attempt_that_took_the_money_moves_its_gift_nowhere_but_success`, `test_only_settle_unknown_writes_a_persons_decision`, and the `settle_unknown` tests below. |
| M4 MEDIUM `set_checkout_ref` overwrites | FIXED | A different page while the gift names one is `Conflict` (the code; `__cause__ is None`). The `checkout_ref is null` filter is gone from the attempt update, so the database's `gift_attempts_guard` also refuses renaming an attempt's page. Naming the same page again still names an open attempt that has none (contract-gaps 69). `at` is now required and stamps `updated_at` (gap 63). Tests: `test_a_second_page_never_replaces_a_live_one`, `test_a_page_named_on_the_gift_before_its_attempt_is_given_to_the_attempt`, `test_naming_a_page_stamps_the_gifts_time`, `test_a_succeeded_gift_named_again_with_its_own_page_changes_nothing`, `test_a_checkout_names_the_gift_and_its_open_checkout_attempt`. |
| M5 MEDIUM concurrent corrections | FIXED | The gift's row is locked, so a second correction of the same gift waits and sees the first; when the insert finds a row committed meanwhile, it is another gift's, so `Conflict`. Tests: `test_the_same_reference_for_another_gift_at_once_is_a_conflict`, `test_the_same_correction_at_once_is_a_repeat` (`test_ledger_adjustments.py`). |
| M6 MEDIUM corrections over the gift | FIXED | Under the gift's row lock, refused when `total + sum(corrections) + new < 0`. Tests: `test_corrections_never_take_back_more_than_the_gift`, `test_two_corrections_at_once_never_pass_the_gift_together`. |
| M7 MEDIUM amount not checked | FIXED | `succeeded` with `payment.amount_cents != total_cents` is `Conflict`, nothing written. Test: `test_success_with_another_amount_is_refused`. |
| L1 LOW `move_gift` lock unproved (R16) | FIXED | `test_two_workers_moving_one_gift_both_end_well`. |
| L2 LOW `set_checkout_ref` lock (R31), filter (R29) | FIXED | R31: `test_two_workers_naming_two_pages_for_one_gift_keep_the_first`. R29: the filter is removed (M4); its replacement is proved by `test_a_page_named_on_the_gift_before_its_attempt_is_given_to_the_attempt`. |
| L3 LOW recurring authorization check (R20) | FIXED | `test_bad_authorizations_are_refused` now asserts the message and `__cause__ is None`. |
| L5 LOW `church_of` in a single-church `service_tx` | FIXED | `CHURCH_OF` adds `where not app_is_service()`. Test: `test_a_service_transaction_is_refused_even_with_a_single_church` (a fresh database holding exactly one church). |
| L6 LOW note says 40 cases | FIXED | `ledger.md` now says 19 and 19. |
| L7 LOW property test weaker than its name | FIXED | Rebuilt: the breakdown is compared with a total built from `gift_events` and `adjustments` alone (no gift status or date read); the tax-date totals with a model; card **and** bank payments with processor times that differ from ours; the database half of the illegal-move test matches the database's message. |
| L8 LOW statement vs totals date | DECIDED (D11, contract) | Kept as the contract says; test `test_a_correction_in_a_later_year_lowers_that_years_statement`. Screens use `breakdown` (recorded time). |
| L9 LOW no limits | FIXED for `unknown_attempts_due` (`UNKNOWN_DUE_LIMIT = 200`, oldest first; `test_unknown_attempts_come_due_a_bounded_number_at_a_time`). NOT for `list_funds`: a church has a handful of funds and truncating the list would hide one from the settings screen; a limit there belongs with a cap on `create_fund`, which nobody has asked for. |
| L4 / R9 | ACCEPTED | The `status = 'succeeded'` filter in `TOTALS_BY_FUND` cannot be proved: only succeeded gifts have an `effective_date`. It stays as a statement of intent. |

### Contract gaps and decisions

| Item | Result |
|---|---|
| Gap 16/17 | `record_unmatched_payment` returns the `UnmatchedPaymentId` or `None`; test asserts it is the row's id. The "only once succeeded" rule is the callers'. |
| Gap 18, D5 | `gift_cancelled`, `method_kind_differs` recorded like every reason: `test_every_reason_for_an_unmatched_payment_is_recorded`. |
| Gap 24 | `test_an_unknown_attempt_is_checked_first_ten_minutes_on`. |
| Gap 25 | `get_attempt(for_update=)`, `latest_attempt(kind=)`: `test_attempts_are_read_one_at_a_time_and_the_latest_first`, `test_get_attempt_for_update_holds_the_row`, separation calls. |
| Gap 48 / D12 | `breakdown(year, zone, recorded_after, recorded_until)`: fund-month cells by the local month of the success event and of each correction's `recorded_at`, window `(after, until]`, exact giver sets. Tests in `test_ledger_funds_and_totals.py` and the property test. |
| D11 | `unsettled_gifts_in_year`: `pending`/`processing`/`unknown` gifts and any gift with an open attempt, counted for every year within `UNSETTLED_SLACK` (3 days) of its latest attempt's start (or its creation). Tests: `test_unsettled_gifts_are_counted_for_every_year_they_could_be_dated_in`, `test_a_gift_stuck_from_an_earlier_year_holds_only_its_own`. |
| `list_adjustments` for P08 | By `gift_id` or by the gift's `payment_ref` (exactly one), in recorded order: `test_corrections_are_listed_by_gift_or_by_payment`. |
| Gap 63 | `at` required on `set_checkout_ref` and `set_next_attempt`, stamps `updated_at`. |
| Gap 65 | `test_a_second_decision_is_refused_by_the_database_as_a_conflict` (the code check bypassed; the trigger's refusal arrives as `Conflict`). |
| Gap 66 | Bank gifts keep `funding = NULL` (`test_a_bank_gift_counts_on_the_day_it_began_and_keeps_no_card_details`). |
| Gap 69 | See M4. |
| Gap 82 | `settle_unknown`: finishes the unknown attempt and moves the gift with `person_decided` in one savepoint, attempt row locked before the gift (the resolver's order). `succeeded` (with payment) makes it `succeeded`; `failed`/`requires_action`/`not_sent` make it `failed` with no retry date. Tests: `test_a_person_finds_the_money_and_settles_attempt_and_gift_together`, `test_a_person_decides_no_money_was_taken_and_nothing_retries_it`, `test_settling_is_all_or_nothing`, `test_settling_refuses_what_a_person_cannot_decide`, `test_an_attempt_still_running_is_not_a_persons_to_settle`. |
| D36 | Nothing in the ledger named `kept_as_new_gift`; the resolutions left are tested. |
| FIX-PHASE(ledger) markers | All three removed (class, `set_checkout_ref`, `set_next_attempt`). |
| R6 real neighbour | `test_ledger_real_stack.py`: authorization text sealed and opened by the real P02 `seal`/`open_sealed` under `LocalKeyVault` in a `ready_church`; another church's keys do not open it. |

## 2. Proofs by removal

Each protection below was removed by one textual change in a scratch copy of `giving/`,
the named test run, and the file restored (script: session scratchpad
`fix-ledger/mutate.py`, real PostgreSQL 16). **All 44 caught.**

H1 card dated by `succeeded_at`; `gifts.succeeded_at` from the processor; `succeeded_at`
required; M7 amount equals total; M1 another live payment refused; a failed gift's payment
is spent; a payment spent by a failed attempt; a live payment on a pending gift; M3 success
only through an attempt that took money; an attempt that took money moves only to success;
no success while another attempt is open; no failure or stop while an attempt is open;
`person_decided` only via `settle_unknown`; `settle_unknown` only an unknown attempt; all or
nothing (savepoint); outcomes a person may choose; payment exactly with money (first
survived: rebuilding the outcome dropped its failure code by accident and refused it
anyway; now `replace` keeps the code and the check alone refuses); outcome and payment
agree; M2 no attempt after money; M4 second page refused by the code; gap 69 same page
again names a new attempt; R31 `set_checkout_ref` row lock; R16 `move_gift` row lock; gap
63 both `at` stamps; M5 same reference for another gift at once; M6 sum over the gift; M6
`record_adjustment` row lock; L5 `church_of` in a service transaction; L9 limit;
`get_attempt(for_update)` locks; `latest_attempt` by kind; `list_adjustments` exactly one
key; breakdown window `(after, until]`, month in the church's zone, only the year asked,
corrections by recorded time, gifts by recorded time, window checked; unsettled counts a
gift being charged, dated by the latest attempt, slack after, slack before, the statuses.

**Not a protection any more (R29).** Putting back the attempt update's `checkout_ref is
null` filter changes nothing observable: the gift and its open attempt always name the same
page, and the code refuses a different one first (proved above). Without the filter the
database's `gift_attempts_guard` would also refuse a rename, which only a bug could reach.

**R9 accepted**, as the review said (L4).

The reviewer's other removals (R1-R8, R10-R15, R17, R23, R30, R32) still have their tests;
none was weakened.

## 3. Shared problems

None blocked this work. Two notes for the foundations / integrator:

1. **M2 in the database.** The brief chose a code-only check for "no attempt after money".
   `gift_attempts_guard`'s insert branch could carry the same rule (migration, not mine).
2. **`CHANGELOG.md`** (ENGINEERING-STANDARDS 3.3 item 10) is shared, so this branch adds no
   entry. Suggested line: "Ledger: gifts are dated by the processor's time; a payment of
   another amount, another live payment, a second attempt after money, a second checkout
   page and corrections beyond the gift are refused; an officer can settle an unknown
   charge; totals come from a recorded-time breakdown."

## 4. What other packages must now know

All 3439 tests of the tree pass against the changed ledger (the neighbours' current tests
did not rely on anything removed), but these are now refusals the neighbours' code must
expect:

- **Everyone moving a gift (P05, P06, P07).** `payment.succeeded_at` is the processor's
  time and dates a card gift; it must never be our clock. `succeeded` with
  `amount_cents != total_cents` is `Conflict`: record an unmatched payment
  (`AMOUNT_DIFFERS`) and alert. A payment other than the gift's live one is `Conflict`
  **even at the same status** (duplicate). Finish the attempt **before** moving the gift:
  `succeeded` needs the named attempt `succeeded`/`processing` and no other open attempt;
  `failed`/`cancelled` need no open attempt at all; an attempt that took money moves its
  gift only to `succeeded`.
- **P06 scheduler.** Cancelling a schedule must skip (or leave for a person) a gift whose
  attempt is still `unknown`/`started`: the ledger refuses `cancelled` then. A finished
  `requires_action` attempt that carries a payment blocks a new attempt (contract, M2):
  a retry after "needs authentication" with a payment id is refused; treat it as a person's
  decision. `set_next_attempt` needs `at`.
- **P05 checkout.** `set_checkout_ref` needs `at` and refuses a second page for a gift that
  has one: make a new gift for a new page. `record_unmatched_payment` returns the id; use it
  as the alert's `subject_id` (contract-gaps 17).
- **P07 webhooks.** Same id rule as P05. `record_adjustment` refuses (`Conflict`) a
  correction that would take back more than the gift: record the event as failed/set aside
  and alert, so P08's self-check sees it.
- **I1 / P10.** The operator's "settle an unknown gift" page calls `settle_unknown` (decided
  `SETTLE_UNKNOWN`, audited by the caller in the same transaction). P10's `TotalsApi` reads
  `breakdown`. P11 holds statements while `unsettled_gifts_in_year` is above 0; a gift
  being charged right now counts.
- Read attempts with `get_attempt`/`latest_attempt`, not the table (gap 25).

## 5. Checks

`bash scripts/check.sh` at the end (PostgreSQL 16 of this session, port 55503): ruff, ruff
format, mypy --strict (116 files), bandit, pip-audit (no known vulnerabilities): clean.
**3440 tests passed**, 0 failed; coverage **100% line and branch** (9505 statements, 2276
branches); core/ and db/ alone 100%. The ledger's own suite: 269 tests (204 before).

One run on a server reused across runs showed `db/bootstrap.py` line 38 (`create role`)
uncovered, because the roles already existed there; with the roles dropped first, as on a
fresh server, it is covered. Not a ledger matter.
