# Review: P08 Deposits and checks (`reconcile/`)

Reviewer: Claude Opus 5.5 session, 2026-12-05, against branch `claude/inspiring-gates-79ar6p`.
Scratch copy, demonstration tests and removal script:
`/tmp/claude-0/s/782697927357/scratchpad/review-reconcile/` (`giving/tests/review/test_review_pure.py`,
`giving/tests/integration/reconcile/test_review_db.py`, `remove.py`). Throwaway PostgreSQL 16 on port 55408,
stopped and removed afterwards. Each demonstration test asserts the faulty behaviour, so **"passed" means the
fault is shown**. Package suite on the scratch copy: 109 passed.

## Findings

| ID | Sev | What | Evidence | Fix |
|---|---|---|---|---|
| F1 | HIGH | **A payout that fails after its month is signed is never flagged.** The pull skips signed months silently, and the self-check compares amount, date and account but not status. The church's records keep a deposit that never reached the bank, and no alert goes out. The builder's own test treats this as correct (`test_reconcile_payouts.py:329-345` asserts `outbox.sent == []` after the payout becomes `FAILED`). | `service.py:218-219` (comment "the self-check still compares it" is untrue for status), `service.py:431`, `_same_facts` `service.py:243-250`. **Demonstrated:** `test_R7_payout_that_fails_after_its_month_is_signed_is_never_flagged`: passed (`report.ok`, no alert, still `matched`). | In the signed-month branch, alert `deposit_mismatch` when `summary.status != stored.processor_status`. Add status to the self-check's `PAYOUT_DIFFERS` comparison. Change the builder's test to expect the alert. |
| F2 | HIGH | **A resolved unmatched payment explains any line, of any amount, any number of times.** Every line of that payment counts as explained: charges, refunds and disputes. No amount check, no count-once rule, and no check against the officer's `resolution_code`. A $50 duplicate paid out as $999.99, paid out twice, refunded $500 and disputed: the payout is `matched` and no line is at fault. A real example: the church refunds a duplicate, the giver then disputes it, and the church loses $50 + $15 silently. | `matching.py:167-173` (`_unmatched`), `:180-181`, `:197-198`; `repository.py:290-294` reads status only. **Demonstrated:** `test_R1_resolved_unmatched_payment_explains_any_amount_and_any_number_of_lines`: passed. | Have `unmatched_payment` return `amount_cents` and `resolution_code`. A charge's gross must equal the amount and may appear once (`select 1 from payout_lines where category='charge' and payment_ref=%s and processor_ref<>%s`). Refund lines are allowed only for `refunded_by_church`, with their sum at least `-amount`. Disputes and returns stay mismatches. |
| F3 | HIGH | **The rate check can lose updates.** `read_rate` has no `FOR UPDATE`, and `write_rate` rewrites the whole row. A match that runs at the same time as a mismatch overwrites it: the state ends `verified`, `last_mismatch_*` is cleared, and P05's `fee_rate_for` then uses a nonprofit rate the processor has just contradicted, so cover-the-fee under-collects. The mismatch email still goes out, but the page says Verified. In the same way, a fee observation running alongside `record_rate_decision` can restore the old rate and state. P07 processes live webhooks at the same time (it only locks the `provider_events` row, per event; `webhooks/repository.py:68`). | `repository.py:387-427`, `service.py:137-143`. **Demonstrated:** `test_R8_concurrent_match_overwrites_a_mismatch_alarm`: passed (alert sent; row `VERIFIED`, `last_mismatch_payment_ref is None`; `get_rate_check` returns `VERIFIED`). | Use `select ... for update` in `read_rate` when the caller will write: `observe_payment_fee`, `record_rate_decision`. Or use a conditional `update ... where updated_at = %s` and re-judge when no row is updated. |
| F4 | HIGH | **A correct payout that resends money from a failed payout is reported as mismatched, and its month can never be signed.** P04 maps Stripe's `payout_reversal` balance transaction to `PAYOUT` (`providers/stripe_shapes.py:107`). Matching requires every `PAYOUT` line to equal `-amount` and leaves it out of the sum, so the payout that carries the returned money fails both checks. Reserve lines (`risk_reserved_funds` and others) fall through to `OTHER`, with the same result. Together with "no resolution path" (hand-back 3.4), one bounced payout blocks two months for good. | `matching.py:230-234,243-244`. **Demonstrated:** `test_R2_failed_payout_reversal_repaid_is_a_mismatch`: passed. | Treat a `PAYOUT` line whose `source_ref` is not this payout's reference as a money line. It is explained by a recorded payout with that reference, status `failed`/`canceled` and the same amount, and is counted once. This needs a P04/P08 contract note. Also decide on the officer-acknowledgement migration (hand-back 3.4). |
| F5 | MEDIUM | **A month can be signed before all its payouts have been pulled.** Nothing requires a pull after the month ends. A payout for the 30th that the processor already reports, but that has not been pulled yet, does not block sign-off. Afterwards it is refused forever: never recorded, never matched. Each day only an alert with the church id and a `payout_not_recorded` finding remain. | `service.py:319-341`, `service.py:209-213`. **Demonstrated:** `test_R9_month_signed_before_its_last_payout_is_pulled`: passed. | In `sign_off_month`, refuse unless a successful pull finished after month end + `PAYOUT_SETTLE`. Or list the month's payouts from the processor and refuse while any is unrecorded. Recording the last pull time needs a column. |
| F6 | MEDIUM | **Sign-off totals are read before the payouts lock is taken.** A payout recorded and matched in between ends up in the signed, frozen month but not in its `totals`. | `service.py:333-338` (totals are read before the trigger's `lock_church_payouts` at insert). **Demonstrated:** `test_R10_signoff_totals_miss_a_payout_recorded_during_the_signoff`: passed (2 matched payouts, `payout_count == 1`). | Run `select lock_church_payouts(%s)` (`giving_app` may execute it) before `month_totals`, inside the savepoint. |
| F7 | MEDIUM | **The pull's look-back has no limit and is held inside a transaction.** `oldest_open_arrival` includes mismatches that can never be resolved (F4, failed payouts, `adjustment`/`other` lines). Every daily pull then re-lists every payout and calls `list_payout_lines` for each, back to the oldest one, all inside one open `tenant_tx` while the HTTP calls run. It also re-alerts every unresolved mismatched payout every day. | `repository.py:157-166`, `service.py:165-172`, `service.py:297-298`. Suspected (code read; not timed). | Cap the look-back at a fixed window plus open payouts in unsigned months up to N. Fetch outside the transaction. Alert only when a payout's verdict changes. |
| F8 | MEDIUM | **Fees are never checked when matching deposits.** A charge line's fee of any size, and `fee` lines of any amount, are accepted. A $100 gift paid out as $10, plus a $30 "fee" line, gives `matched`. In the default rate state (`not_applied`) nothing compares fees with any rate. | `matching.py:175-189, 239-240`. **Demonstrated:** `test_R3_any_fee_on_a_charge_or_fee_line_is_accepted`: passed. | For clean card charges, compare the fee with `fee_for` at the rate `fee_rate_for` gives (the standard rate until verified), and flag a difference (a separate code is fine). Accept standalone `fee` lines only when fees are known to be billed separately, or show them as their own total that the officer must accept. |
| F9 | LOW | **The rate check can verify on fees that cannot tell the rates apart.** At 50 or 51 cents, 2.9%+30 and 2.2%+30 both give 31. Two such gifts verify the nonprofit rate while the processor still charges the standard rate. This is reachable only if a church sets `min_gift_cents` below about 52 (default 500), or through the "suggest a small card gift" advice in PLAN 3.2. | `rate.py:385-413`. **Demonstrated:** `test_R5_two_small_gifts_at_the_STANDARD_rate_verify_the_nonprofit_rate`: passed. | Count a match only when `expected_fee(entered) != expected_fee(settings.card)`. |
| F10 | LOW | **A gift on the approval day itself is judged.** A gift taken earlier that day at the standard rate raises the alarm. | `rate.py:379`. `test_R6_...`: passed. Suspected in practice (when Stripe's switch takes effect is unverified). | Judge only payments created after the decision was recorded (`changed_at` at decide) or from the day after `approved_on`. |
| F11 | LOW | **The re-check of a matched payout whose processor status changes (paid to failed) has no test.** | Removal 15 survived (table below). The behaviour itself works: `test_R11_...` passes with the code intact and fails without it. | Add R11 to the suite. |
| F12 | LOW | **Three of the four `LINE_LINK_WRONG` conditions are untested:** category, gift total, adjustment amount. | Removals 20, 23 and 24 survived. | Add tampering cases for each. |
| F13 | LOW | **A refund or dispute line without `payment_ref` skips the `WRONG_GIFT` check.** It matches an adjustment on any gift that has that refund or dispute id. | `matching.py:201`. `test_R4_...`: passed. Low because the ids are unique at the processor. | When `payment_ref` is `None`, treat the line as a mismatch, or require P04 always to set it. |
| F14 | LOW | **A payout that is already matched, with the same amount, date and status, is never re-checked.** If the processor later reports its lines differently, nothing notices. | `service.py:221-226`. Suspected. | Compare the line set before the early return. This is cheap: `lines_of` is already read in `_store_lines`. |
| F15 | LOW | **PLAN 6.5 "fund totals plus fees plus corrections equal the payout" is recorded, never checked.** `gross_by_fund_cents` uses an inner join, so unlinked lines drop out silently. | `repository.py:349-357`. | Assert the identity at sign-off, or record the unexplained remainder explicitly. |
| F16 | LOW | **The hand-back and a code comment claim more than the code does.** `service.py:219` says the self-check still compares a signed month's payouts (it does not compare status: F1). The hand-back's "nothing counted twice" is untrue for unmatched payments (F2). | See F1, F2. | Correct after fixing. |

No finding on separation or privacy. Every statement runs on a `tenant_tx` connection or through the
pool's advisory-lock connection, and that connection only takes and releases the lock. Alert
parameters are codes and ids. Exception texts are fixed strings. Nothing is logged. No SQL is built
by string formatting.

## BUILD.md P08, line by line

| Item | Verdict |
|---|---|
| Pull payouts and lines | Done (`service.py:147-177`). Only the active account (disclosed). Look-back has no limit (F7). |
| Match each line to a gift or adjustment | Done for gifts and adjustments. Done wrongly for unmatched payments (F2). |
| Matched or mismatched to the cent | Done for the sum. Gaps: F1 (failure after sign-off), F4 (correct payouts never match), F8 (fees unchecked). |
| Cope with fees billed separately | Partly. Contradiction check done (`matching.py:177`). Lump `fee` lines accepted unchecked. Fees-report fallback not done (disclosed). |
| Month sign-off, policy decides how many | Done (`service.py:319-351`). F5, F6. |
| Self-check (ledger vs itself, vs processor) with alerts | Done. Gap: F1. |
| Nonprofit rate check | Done. F3 (race), F9. "Applied" step and "suggest small gift" not done (disclosed). |
| Tests: every line type; one missing cent; negative payouts | Done (`test_a_payout_of_every_line_type_is_recorded_and_matched`, `test_a_single_missing_cent_is_caught*`, `test_a_negative_payout_is_matched`). |
| Tests: rate fixtures (nonprofit, standard, Amex, international, zero, late); two verify, one alarms | Done (`tests/unit/reconcile/test_reconcile_rate.py`, `test_reconcile_rate_db.py`). |

## Removal experiments

Each protection was removed in the scratch copy, one exact replacement at a time (`remove.py`), and the
**whole** P08 suite was run (unit, property, integration). "Caught" means at least one test failed.

| # | Protection removed | Result |
|---|---|---|
| 1 | Sum equal to the cent (tolerate 1 cent) | Caught: `test_a_single_missing_cent_is_caught[1]` |
| 2 | Charge gross = gift total | Caught: `test_each_way_a_line_can_be_off` |
| 3 | Gift counted once across payouts (SQL) | Caught: `test_the_same_payment_on_two_lines_is_counted_once` |
| 4 | An open unmatched payment is not explained | Caught: `test_an_unmatched_payment_is_explained_only_once_an_officer_has_decided` |
| 5 | Correction on the line's own payment | Caught: `test_each_way_a_line_can_be_off` |
| 6 | Zero fee never read as free | Caught: `test_a_zero_fee_is_never_read_as_free[zero0]` |
| 7 | Same payment counts once | Caught: `test_the_same_payment_seen_twice_counts_once` |
| 8 | `changed_at = max(at, created_at)` | Caught: `test_a_payment_whose_clock_runs_ahead_still_counts_once` |
| 9 | Nothing judged before the approval date | Caught: `test_a_payment_from_before_the_approval_date_is_not_judged` |
| 10 | A verified rate still alarms | Caught: `test_a_verified_rate_alarms_when_a_clean_gift_stops_matching` |
| 11 | Only US cards | Caught: `test_an_unclean_gift_is_never_judged[international]` |
| 12 | Self-check `PAYOUT_DIFFERS` | Caught |
| 13 | Signed month's payouts skipped by the pull | Caught |
| 14 | Changed payout facts mean a mismatch | Caught |
| **15** | **Matched-payout skip requires the same processor status (`service.py:224`)** | **NOT caught: 109 passed** |
| 16 | Sign-off only after the month ends | Caught |
| 17 | Billed separately with a fee shown | Caught |
| 18 | Failed payout is a mismatch by its whole amount | Caught |
| 19 | Self-check `COUNTED_TWICE` | Caught |
| **20** | **Self-check `LINE_LINK_WRONG`: gift total compare** | **NOT caught: 109 passed** |
| 21 | Look back to the oldest open payout | Caught |
| 22 | Payout's own line = -amount | Caught |
| **23** | **Self-check `LINE_LINK_WRONG`: adjustment amount compare** | **NOT caught: 109 passed** |
| **24** | **Self-check `LINE_LINK_WRONG`: category check** | **NOT caught: 109 passed** |
| 25 | Self-check sum of adjustments above 0 | Caught |
| 26 | Self-check `RETURN_NOT_RECORDED` | Caught |
| 27 | Self-check: processor amount differs | Caught |
| 28 | Deposit-mismatch alert when the database refuses | Caught |

Other test quality: `test_a_signed_months_payouts_are_left_alone` asserts the F1 defect as intended
behaviour. I found no assertion-free tests and no over-broad `pytest.raises` in P08's tests.

## Contract problems and work-arounds (builder's section 3)

1. **Rate counting by `updated_at`.** Safe against double counting a single payment when run one at a time
   (re-tested: removals 7 and 8 are caught). Not safe when two observations run at the same time (F3). It
   depends on `write_rate` being the only writer of `updated_at`, which holds today: there is no trigger.
2. **Failed refund as a positive `refund` line.** P04 does map `refund_failure` to `REFUND`
   (`stripe_shapes.py:101`), with `source_ref` set to the balance transaction's `source`. P04 must make
   sure that is the `re_` id for refund failures.
3. **Reading other packages' tables directly.** Allowed by package-contracts rule 2. It ties P08 to
   P03's `processor_ref` conventions and to `unmatched_payments` columns.
4. **No resolution path.** This turns into a routine permanent block through F4 and reserve lines. It
   needs a decision before going live.
6. **Early sign-off refused in code.** Correct, but incomplete: F5.

## For the integrator

What P08 needs from others:
- **P04:** stop mapping `payout_reversal` to `PAYOUT`, or agree on F4's rule. Always set `payment_ref`
  on refund, dispute and return lines (F13). `list_payouts(since)` filters on `arrival_date >= since`.
  `PaymentState.fee_cents` must be the processing fee only: if Stripe ever adds other fee types to
  `balance_transaction.fee`, F10-style false alarms follow.
- **P07:** either run `observe_payment_fee` one at a time per church, or P08 adds `FOR UPDATE` (F3).
- **P03:** adjustment `processor_ref` conventions as in `contracts.ledger`. `unmatched_payments.amount_cents`
  and `resolution_code` must be reliable once F2 is fixed.
- **I1:** run `pull_payouts` before offering sign-off, and refuse sign-off until a pull after month end
  has succeeded (F5). Write the audit entry in the same transaction as `sign_off_month`. Run
  `self_check` daily. Shane/Fable must decide on the officer-acknowledgement migration (F4, hand-back 3.4).
- **Pool:** at least two connections per running pull.

What others need from P08: `get_rate_check` (P05), `observe_payment_fee` (P07, may repeat), and the alert
parameters listed in hand-back section 4 (P11).

## What held up

- The sum to the cent, including negative payouts, and the payout's own line = -amount.
- A gift or adjustment is never counted twice, within a payout or across payouts.
- Payout facts never change, and the database freezes a signed month.
- A database refusal costs one payout, not the whole pull.
- The advisory lock allows one pull at a time.
- Rate-check rules for clean gifts: zero and late fees, Amex and international cards, the approval date, and two different payments to verify.
- Self-check alerting and quiet outages.
- Every protection the builder listed (re-run sample above) is caught by a test.
