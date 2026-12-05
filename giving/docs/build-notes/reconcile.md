# P08 hand-back: Deposits and checks (`reconcile/`)

Builder: one Claude Opus 5.5 session, 2026-12-05, in its own worktree, on branch
`worktree-agent-a55bfbf913b54b177`. Not pushed; no pull request. Specification: BUILD.md P08,
`docs/dev/package-contracts.md` P08, PLAN parts 3 and 6.5, ENGINEERING-STANDARDS M7.

**Starting point.** The worktree was created on `main` (`c629936`), which has no `giving/`
folder. The branch had no commits of its own and `main` is an ancestor of the foundations,
so it was moved forward to the brief's commit `77ed73f` (`git reset --keep`, a fast-forward:
no history rewritten, nothing merged or rebased). Nothing outside the worktree was touched.

## 1. What was built

| File | What it is |
|---|---|
| `src/giving/reconcile/__init__.py` | Exports `Reconciler` (the `ReconcileApi`) and `MonthSignoffStatus`. |
| `src/giving/reconcile/matching.py` | Pure rules matching one payout to the ledger to the cent: line by line (charge, refund, failed refund, dispute, dispute won, return, fee, the payout's own line, unexplained categories), nets must equal the amount, nothing counted twice, unpaid payouts left pending, failed ones a mismatch. |
| `src/giving/reconcile/rate.py` | Pure rules of the nonprofit rate check: what is a clean gift, the expected fee, judge one payment, record the officer's decision. |
| `src/giving/reconcile/repository.py` | Every SQL statement of P08: writes `payouts`, `payout_lines`, `month_signoffs`, `rate_check`; reads `tenant_settings`, `users`, `gifts`, `adjustments`, `unmatched_payments`; `SqlLedgerView` for matching; month totals. |
| `src/giving/reconcile/selfcheck.py` | The self-check's finding codes, its SQL checks of the ledger against itself, and the report. |
| `src/giving/reconcile/service.py` | `Reconciler`: `pull_payouts`, `payout_verdict`, `sign_off_month`, `signoff_status`, `get_rate_check`, `record_rate_decision`, `observe_payment_fee`, `self_check`, `run_self_check`; officer alerts through `enqueue_email`. |
| `tests/unit/reconcile/fakes.py` | In-memory `LedgerView` and a payout-line maker. |
| `tests/unit/reconcile/test_reconcile_matching.py` | 16 tests: every line type, a missing cent, negative payouts, every way a line is off. |
| `tests/unit/reconcile/test_reconcile_rate.py` | 21 tests (with parameters, 37 cases): nonprofit rate, standard rate, Amex, international, zero fee, late fee, two matches verify, one mismatch alarms; a Hypothesis test that only the exact fee matches. |
| `tests/property/reconcile/test_reconcile_matching_properties.py` | 4 Hypothesis tests over generated payouts (2000 examples each under the `ci` profile). |
| `tests/integration/reconcile/conftest.py` | In-test fakes: `FakeFactory`/`FakeProcessor` (P04), `Outbox` (P11's `enqueue_email`, checking parameters and keys as P11 will), a dummy vault; ledger rows written through the shared factories. |
| `tests/integration/reconcile/test_reconcile_payouts.py` | 18 tests: pull, match, link, re-check, lock, signed months, races, separation. |
| `tests/integration/reconcile/test_reconcile_signoff.py` | 7 tests: totals, refusals, two signers, church time zone, active users. |
| `tests/integration/reconcile/test_reconcile_rate_db.py` | 3 tests: the rate check end to end against `rate_check` and `fee_rate_for`. |
| `tests/integration/reconcile/test_reconcile_selfcheck.py` | 12 tests (17 cases), including rows changed behind the program's back. |
| `tests/integration/reconcile/test_reconcile_repository.py` | 2 tests: reads see only their own church. |

### How the main pieces behave

- **`pull_payouts(tenant_id, since)`** takes `LockName.PAYOUT_PULL` with `ADVISORY_TRY_LOCK` on a
  pool connection it holds for the run (another worker holding it: returns 0 at once). In one
  `tenant_tx` it asks `provider_for` and fetches payouts arriving since
  `min(since, oldest payout still pending or mismatched in an unsigned month)` and their lines.
  Then each payout is recorded and checked in **its own** `tenant_tx`, so a payout the
  database refuses (a month signed meanwhile) costs only that payout, with an alert. A new
  payout is inserted with its lines; a known one is re-checked unless it is already matched
  with the same facts and status, or its month is signed (frozen, D37: not even tried). A
  payout whose amount, date or account the processor now reports differently, a line reported
  differently or under another payout, and a recorded line no longer reported are all
  mismatches (recorded facts never change). Lines are linked to their gift or adjustment
  only when they match completely. Returns the number of payouts recorded or re-checked.
- **Matching rules** are in the `matching.py` docstring. In short: the net of every line
  except the payout's own line must equal the amount exactly; charges need a succeeded gift
  of the same total; refunds, disputes, dispute reversals and returns need the adjustment of
  the same kind, processor id and amount, on the same payment's gift; `fee` lines explain
  themselves; `adjustment`/`other` lines never do; a payment the ledger recorded as unmatched
  is explained once an officer has resolved it; no gift or adjustment explains two lines;
  `pending`/`in_transit` payouts stay `pending`; `failed`/`canceled` ones are a mismatch by
  their whole amount.
- **`sign_off_month(conn, month, by, at)`**: refuses (`Conflict`) a month that has not ended in
  the church's time zone, a person who is not an active user of this church, a second
  signature by the same person, and (from the database's trigger) a month with a pending or
  mismatched payout; the refusal is inside a savepoint, so the caller's transaction stays
  usable. Records totals as JSON: payout count and sum, net by line category, fees taken
  (fee columns plus standalone fee lines), and gross by fund (PLAN 6.5 "by fund"). Returns
  how many have signed; `signoff_status` compares that with `ChurchPolicy.signoffs_required`.
- **Rate check**: `record_rate_decision` moves to `church_says_approved` from any state with
  the entered rate (no cap; approval date not after today in the church's zone) and restarts
  the count. `observe_payment_fee` judges per `rate.py`; a mismatch moves to `mismatch`,
  records when and which payment, and alerts (`rate_mismatch`). `get_rate_check` is what P05
  passes to `fee_rate_for`.
- **Self-check** (`run_self_check` returns the findings; `self_check` the contract's bool):
  ledger against itself (the sum of a gift's adjustments within `[-total, 0]` and each
  reversal no larger than its original, once the gift's corrections are 24 hours old;
  adjustments only on succeeded gifts; status equals latest event; events numbered and
  chained; matched payouts still add up; nothing linked twice; links to the right gift and
  amount) and against the processor (gifts succeeded in the last 35 days are still succeeded
  payments of the same amount; a returned bank debit has its `return` adjustment; every
  processor payout older than a day is recorded with the same amount and date). One
  `self_check_failed` alert a day; an unreachable processor fails the check without alerting.

## 2. What was not built, and why

- **No way for an officer to accept a line or payout the ledger cannot explain** (a processor
  `adjustment`/`other` line, a failed payout). Such a payout stays `mismatch` and its month
  cannot be signed. The schema has no place to record "a person found out what this was";
  that is a decision, not a builder's (see 3.4).
- **"If a week passes with no clean gift, suggest a small card gift"** (PLAN 3.2 step 2): page
  wording for I1. `rate_check.updated_at` approximates the last change; there is no column for
  the last clean match.
- **Moving the rate check to `applied`** (PLAN 3.2 "Applied (date)"): `ReconcileApi` has no
  method for it (see 3.5).
- **The yearly tie to the processor's 1099-K** (PLAN 6.5): needs the processor's form figures,
  which no contract carries.
- **The fees-report fallback when fees are billed separately** (PLAN 3.2 "falls back to
  Stripe's fees report"): no contract reads that report. Such payments are simply not judged.
- **Payouts on a replaced (disabled) processor account** are not pulled: `provider_for` gives
  only the active account, as the contract says for a payout pull.
- **Audit entries** for sign-off: P08 may not call `audit` (package-contracts); I1 writes it.

## 3. Contract problems

1. **`rate_check` cannot tell two payments apart.** It keeps `clean_match_count` but not which
   payment was counted, and P07 will call `observe_payment_fee` more than once for one payment
   (`payment_intent.succeeded`, then `charge.updated`). Counting the same payment twice would
   verify the rate on one gift, which the contract forbids. **What I did** (no schema change,
   no `CONTRACT GAP` code needed): a match counts only if its payment was created after
   `rate_check.updated_at`, and a counted match sets `updated_at` to
   `max(now, payment.created_at)`. A payment can then never count twice, even with the
   processor's clock ahead of ours; the cost is that a payment created before the previous
   count was written does not count, which only delays verification. Tests:
   `test_the_same_payment_seen_twice_counts_once`,
   `test_a_payment_whose_clock_runs_ahead_still_counts_once`. **Request:** a later migration
   adds `rate_check.last_clean_payment_ref` (or a small table of counted payments) so the rule
   can say what it means.
2. **No payout line category for a failed refund.** `PayoutLineCategory` has `refund` but no
   refund failure, while `AdjustmentKind` has `refund_reversal`. **Assumed** (P04 must do the
   same): a failed refund is a `refund` line with a **positive** gross and the same `re_` id in
   `source_ref`; it matches the `refund_reversal` adjustment.
3. **No ledger read for adjustments by (kind, processor reference),** and `LedgerApi` reads
   return whole records P08 does not need. P08 reads `gifts`, `adjustments` and
   `unmatched_payments` with its own SQL (package-contracts rule 2: "everyone else reads it").
   Likewise it reads `tenant_settings` (time zone, policy) and `users.status` directly, since
   `TenancyApi` is not in its "may call" list. It writes none of them.
4. **Unexplainable lines have no resolution path** (2 above). Today a processor `adjustment`
   or `other` line, or a failed payout, blocks the month for good. Decision needed: either
   such lines are accepted as explained (weaker), or a migration adds an officer's
   acknowledgement (code + who + when) on `payout_lines`, which P08 would then honour.
5. **No `applied` step in `ReconcileApi`.** `rate_check.applied_on` and the `applied` state
   exist but no contract method sets them.
6. **The database does not stop a month being signed before it ends.** A month signed early
   freezes it, and a later payout for it is refused. P08 refuses it in code (church time zone;
   `test_a_month_cannot_be_signed_before_it_ends_in_the_church_zone`); a database rule would
   need the church's zone in the trigger.
7. **`pull_payouts` returns `int`** with no stated meaning; defined here as payouts recorded
   or re-checked.
8. `payout_lines.created_at` holds our time of recording, not the processor's line time
   (consistent with other tables' `created_at`).

## 4. Assumptions other packages must share

- **P04 (`list_payouts`, `list_payout_lines`, `PaymentState`):** `list_payouts(since)` filters
  on `arrival_date >= since`. A charge line's `payment_ref` is the payment (`pi_`); a refund
  line's `source_ref` is the refund id (`re_`), a dispute or dispute-reversal line's
  `source_ref` the dispute id (`du_`), a return line's `payment_ref` the payment; a failed
  refund is as in 3.2. Fees billed separately: charge lines show fee 0 with
  `fee_billed_separately`, the lump arrives on `fee` lines (in some payout). The payout's own
  line, if listed, has `net = -amount`. A line belongs to one payout (its reference is
  unique per church). `PaymentState.fee_cents` is `None` until known and `0` with the flag
  when billed separately; `card_country` is ISO two letters.
- **P03:** adjustments use the `processor_ref` conventions in `contracts.ledger` (P08 matches
  on them); `gifts.payment_ref` is set at success and is the payout line's `payment_ref`.
- **P07:** may call `observe_payment_fee` for every payment event, repeatedly; it is safe.
- **P11:** `officer_alert` parameters from P08: `alert` = `deposit_mismatch` (subject: the
  payout id, or the church id when no payout row exists), `rate_mismatch` and
  `self_check_failed` (subject: the church id); `day` is the church's local date. The
  template can show which lines are off with `Reconciler.payout_verdict` (codes only; the
  stored `reconcile_status` is the authority).
- **P05:** reads `get_rate_check(conn)` for `fee_rate_for`.
- **I1:** the sign-off page decides `SIGN_OFF_MONTH`, writes the audit entry, then calls
  `sign_off_month` in the same transaction.

## 5. The proofs

Each protection was removed in a scratch copy of `giving/` (one exact textual replacement,
script `remove.py` in the session scratchpad) and the named test(s) run. **All 46 failed with
the protection removed** and pass with it.

| # | Protection removed | Test that then fails |
|---|---|---|
| 0 | nets must equal the payout amount | `test_a_single_missing_cent_is_caught` (unit, db), `test_any_difference_in_the_amount_is_caught_to_the_cent` |
| 1 | charge gross = gift total | `test_each_way_a_line_can_be_off` |
| 2 | charge's gift has succeeded | `test_each_way_a_line_can_be_off` |
| 3 | one gift, one line within a payout | `test_one_gift_never_explains_two_lines` |
| 4 | one gift, one line across payouts (SQL) | `test_the_same_payment_on_two_lines_is_counted_once` |
| 5 | one adjustment, one line | `test_one_adjustment_never_explains_two_lines` |
| 6 | adjustment amount = line gross | `test_each_way_a_line_can_be_off` |
| 7 | adjustment on the line's payment | `test_each_way_a_line_can_be_off` |
| 8 | open unmatched payment not explained | `test_an_unmatched_payment_is_explained_only_once_an_officer_has_decided` |
| 9 | `adjustment`/`other` never explained | `test_each_way_a_line_can_be_off` |
| 10 | billed separately means fee 0 | `test_billed_separately_with_a_fee_shown_is_a_contradiction` |
| 11 | payout's own line = -amount | `test_the_payouts_own_line_must_be_minus_its_amount` |
| 12 | failed/cancelled payout never arrived | `test_a_payout_that_never_arrived_is_a_mismatch_by_its_whole_amount`, `test_a_failed_payout_is_a_mismatch` |
| 13 | unpaid payout not judged | `test_a_payout_not_yet_paid_stays_pending_but_links_its_lines`, `test_a_pending_payout_waits_and_is_judged_once_paid` |
| 14 | line reported differently | `test_a_line_the_processor_now_reports_differently_is_a_mismatch` |
| 15 | line under a second payout | `test_a_line_reported_under_a_second_payout_is_not_counted_again` |
| 16 | recorded line no longer reported | `test_a_recorded_line_the_processor_no_longer_reports_is_a_mismatch` |
| 17 | changed payout facts | `test_changed_payout_facts_make_a_mismatch[arrival]` |
| 18 | signed month's payouts not touched | `test_a_signed_months_payouts_are_left_alone` |
| 19 | a refusal costs one payout, not the pull | `test_a_month_signed_while_the_pull_runs_loses_only_that_payout` |
| 20 | look back to the oldest open payout | `test_a_correction_recorded_later_turns_a_mismatch_into_a_match` |
| 21 | one pull at a time (lock) | `test_a_second_worker_does_nothing_while_one_holds_the_pull_lock` |
| 22 | deposit mismatch alerts | `test_a_single_missing_cent_is_caught_alerted_and_blocks_the_month` |
| 23 | sign-off only after the month ends | `test_a_month_cannot_be_signed_before_it_ends_in_the_church_zone` |
| 24 | sign-off only by an active user | `test_only_an_active_user_signs` |
| 25 | refusal inside a savepoint | `test_a_month_with_an_unchecked_or_mismatched_payout_cannot_be_signed` |
| 26 | one signature per person | `test_two_people_sign_when_the_church_asks_for_two` |
| 27 | zero fee never free | `test_a_zero_fee_is_never_read_as_free` |
| 28 | only Visa, Mastercard, Discover | `test_an_unclean_gift_is_never_judged` |
| 29 | only US cards | `test_an_unclean_gift_is_never_judged`, `test_reconcile_rate_db.py` |
| 30 | two matches to verify | `test_two_clean_matches_in_a_row_verify`, `test_reconcile_rate_db.py` |
| 31 | same payment counts once | `test_the_same_payment_seen_twice_counts_once` |
| 32 | processor clock ahead still once | `test_a_payment_whose_clock_runs_ahead_still_counts_once` |
| 33 | nothing before the approval date | `test_a_payment_from_before_the_approval_date_is_not_judged` |
| 34 | unknown fee not judged | `test_a_late_fee_waits_then_is_judged` |
| 35 | rate alarm emails | `test_the_rate_check_verifies_on_two_clean_gifts_and_alarms_on_one_mismatch` |
| 36 | sum of adjustments bounded | `test_corrections_adding_up_to_more_than_the_gift_are_found_once_settled` |
| 37 | settle window for corrections | same |
| 38 | reversal no larger than original | `test_a_reversal_without_its_original_is_found_once_settled` |
| 39 | an outage alone does not alarm | `test_an_unreachable_processor_fails_the_check_without_alarming` |
| 40 | gifts compared with the processor | `test_a_gift_the_processor_disagrees_with_is_found` |
| 41 | unrecorded return found | `test_a_bank_return_the_ledger_has_not_recorded_is_found` |
| 42 | payout never pulled found | `test_a_payout_never_pulled_is_found_once_it_is_a_day_old` |
| 43 | self-check alerts | `test_reconcile_selfcheck.py` |
| 44 | status equals latest event | `test_a_row_changed_behind_the_programs_back_is_found[gift_status_not_latest_event]` |
| 45 | matched payouts still add up | `test_a_row_changed_behind_the_programs_back_is_found[matched_payout_does_not_add_up]` |

Three tests were strengthened after the first round showed them passing for another reason
(17, 18 and 14): see commit `58268c0`. Two protections are deliberately double and not
provable alone: the explicit advisory unlock after a pull (the pool also releases every
advisory lock when a connection is returned) and the check for a signed month before
inserting a payout (the database's trigger refuses it too; the code path that catches that
refusal is proof 19).

Also relied on, from the database and already proved in Phase 0: payouts' facts never
change, a signed month's payouts and lines are frozen
(`test_the_database_keeps_a_signed_months_lines_frozen` shows P08's own writer is refused),
and sign-off is refused while a payout is pending or mismatched.

## 6. Check results

`bash scripts/check.sh` with the suite's own throwaway PostgreSQL 16, Python 3.13.18:

```
== ruff check                All checks passed!
== ruff format --check       155 files already formatted
== mypy --strict src         Success: no issues found in 52 source files
== bandit -q -r src          (no output)
== pip-audit                 No known vulnerabilities found
== pytest --cov --cov-branch 927 passed; TOTAL 2665 statements, 0 missed, 458 branches, 0 partial: 100%
== core/ and db/ alone       TOTAL 351, 0 missed, 84 branches: 100%
All checks passed.
```

`giving.reconcile` alone (`pytest tests/unit/reconcile tests/property/reconcile
tests/integration/reconcile --cov=giving.reconcile --cov-branch`): 109 passed; 618
statements, 140 branches, **100% line and branch**. No `pragma: no cover`, no `noqa`, no new
dependency. The property tests also pass under `HYPOTHESIS_PROFILE=ci` (2000 examples).

Note for anyone reusing a long-lived test cluster through `GIVING_TEST_DATABASE_URL`: the
roles then already exist and `db/bootstrap.py` line 38 shows as uncovered; the check script's
own fresh cluster covers it.

## 7. For the integrator

Construct once at start-up:

```python
reconciler = Reconciler(
    pool=pool,
    clock=clock,
    providers=provider_factory,
    enqueue_email=notify.enqueue_email,
    vault=vault,
)
```

- **Jobs (I1's command line or scheduler), per active church:** `pull_payouts(tid,
  since=local today - 40 days)` daily (the pull also looks back to any open payout), then
  `self_check(tid)` daily. Neither needs a caller's transaction. `pull_payouts` raises
  `SwitchedOff` if the church has no active processor account; skip that church.
- **P07:** inside its `tenant_tx`, `reconciler.observe_payment_fee(conn, payment, at=now)` for
  every fetched payment whose fee may be known.
- **P05:** `fee_rate_for(method, funding, settings.fee_rates, reconciler.get_rate_check(conn))`.
- **Pages (I1):** `record_rate_decision` after `decide` allows managing settings;
  `sign_off_month` after `decide` allows `SIGN_OFF_MONTH` for the user, with the audit entry in
  the same transaction; `signoff_status` and `payout_verdict` for display (codes and ids only).
- The pool must allow at least two connections per running pull (one holds the lock).
- Nothing at start-up beyond the migrations: `rate_check` rows come from `create_tenant`.

## 8. After the review (fix phase)

The fix phase changed several rules above: see `fix-reconcile.md` (2026-12-06). In short:
`Reconciler` also takes `audit=` and `tenancy=` (defaults: `giving.audit.audit`, `Tenancy()`);
`pull_payouts` no longer raises `SwitchedOff` (it visits every non-pending account); fee lines
not billed separately, reserves and processor adjustments need an officer's acknowledgement;
sign-off needs a pull after the month settled; the self-check also counts what waits for a
person. Where this note and `fix-reconcile.md` differ, `fix-reconcile.md` is current.
