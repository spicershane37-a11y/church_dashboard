# P08 reconcile: fix-phase hand-back

Builder: one Claude Opus 5.5 session, 2026-12-06, in its own worktree on branch
`worktree-agent-a5dd0e720629ec08a`, reset (clean, no commits of its own) to the foundations
commit `9433a1f`. Not pushed; no pull request; nothing outside `src/giving/reconcile/`, P08's
test folders and P08's build notes was changed. Work list: `fix-phase-brief-per-package.md`
section P08. Throwaway PostgreSQL 16 on port 55508 (data in `/tmp/fix-reconcile-pg`);
scratch copy, edit scripts and the removal script `remove.py` in
`/tmp/claude-0/s/782697927357/scratchpad/fix-reconcile/`.

Commits: `1bf4226` (the fixes and their tests), `066f6f4` (real-stack tests, coverage, build
note pointer), `9cbd61e` (status-change ordering, the last two removal gaps), and this note.

## 1. The work list

Tests named below are in `tests/{unit,integration,property}/reconcile/`; `pay` =
`test_reconcile_payouts.py`, `ack` = `test_reconcile_acknowledge.py`, `sc` =
`test_reconcile_selfcheck.py`, `so` = `test_reconcile_signoff.py`, `rdb` =
`test_reconcile_rate_db.py`, `m` = `test_reconcile_matching.py`, `r` = `test_reconcile_rate.py`,
`rs` = `test_reconcile_real_stack.py`, `repo` = `test_reconcile_repository.py`.

### Review findings

| Item | Sev | Result |
|---|---|---|
| F1 payout failing after sign-off | HIGH | **FIXED** `1bf4226`, `9cbd61e`. The signed month never changes; the pull records a `payout_status_changes` row (from the latest known status), alerts `PAYOUT_REOPENED`, audits `payout.reopened` (actor `SYSTEM`/`reconcile`), once per new status. The self-check compares status (any difference in a signed month; a processor "failed/canceled" in any month) and reports every unanswered change daily. `Reconciler.acknowledge_status_change` answers one (see 3.2). Tests: pay `test_a_payout_that_fails_after_its_month_is_signed_is_flagged` (the builder's old test that asserted the defect is replaced), sc `test_a_signed_months_payout_whose_status_differs_is_found`, ack `test_a_status_change_is_acknowledged_once`, repo `test_the_latest_status_change_is_the_last_written_even_at_the_same_time`, rs (xfail, needs P04 `fail_payout`). |
| F2 resolved unmatched explains anything | HIGH | **FIXED** `1bf4226`. Only a charge line, of the unmatched payment's own amount, and only the first such line recorded (in this payout and across payouts, by `(created_at, processor_ref)`). Refunds/disputes of it are `NO_ADJUSTMENT` (an officer acknowledges them). m `test_a_resolved_unmatched_payment_explains_one_charge_of_its_own_amount_once`, pay `test_a_resolved_duplicate_payment_explains_one_charge_of_its_amount_in_the_database` (real P03 ledger). |
| F3 rate check loses updates | HIGH | **FIXED** `1bf4226`. `read_rate(lock=True)` (`select ... for update`) in `observe_payment_fee`, `record_rate_decision`, `record_rate_applied`. rdb `test_a_match_and_a_mismatch_at_the_same_time_never_lose_the_alarm`, `test_every_writer_of_the_rate_check_locks_its_row[observe,decide,applied]`. `LockName.RATE_CHECK` not needed. |
| F4 re-sent failed payout and reserves block the month | HIGH | **FIXED** `1bf4226`. `PAYOUT_REVERSAL` is explained by a recorded payout of that id whose latest known status is failed/canceled, of the same amount, once, never the payout itself. `RESERVE`, `ADJUSTMENT`, `OTHER` and unbilled `FEE` lines are explained once an officer acknowledges them (`acknowledge_line`); a failed payout is settled by acknowledging its own `payout` line as `payout_failed`. m `test_a_payout_reversal_is_explained_by_a_failed_payout_of_ours_once`, `test_a_payout_that_never_arrived_is_settled_by_acknowledging_its_own_line`, pay `test_a_failed_payout_resent_in_a_later_one_matches_both_once_acknowledged`, ack (all), rs `test_a_reserve_keeps_the_payout_open_until_acknowledged` (xfail, needs P04 `add_reserve`). |
| F5 sign-off before the last pull | MEDIUM | **FIXED, with a limit (no column; see 3.1)** `1bf4226`. `payouts.updated_at` now means "last seen by a pull": the pull stamps every payout it lists in an unsigned month (`mark_seen`); an acknowledgement does not. Sign-off refuses unless every payout of the month was seen at or after local midnight after the month + `PAYOUT_SETTLE`, and some payout of the church was (for a month with none). so `test_a_month_is_signed_only_after_a_pull_has_seen_it_settled`, `test_a_pull_before_the_settle_time_is_not_enough`, `test_every_payout_of_the_month_must_have_been_seen_since_it_settled`, ack `test_an_acknowledgement_after_the_month_settled_is_not_taken_for_a_pull`. |
| F6 totals before the payouts lock | MEDIUM | **FIXED** `1bf4226`. `lock_church_payouts` before `month_totals`. so `test_the_payouts_lock_is_taken_before_the_totals_are_read`, `test_a_payout_written_while_another_signs_waits_for_the_sign_off`. |
| F7 look-back unbounded, in one transaction | MEDIUM | **FIXED** `1bf4226`. Open payouts pull the look-back back at most `PULL_LOOKBACK_LIMIT` (100 days); accounts are opened in one short transaction, every processor call runs with none open, each payout is recorded in its own; `DEPOSIT_MISMATCH` only when a payout's status or mismatch amount changes. pay `test_the_look_back_to_open_payouts_is_capped`, `test_no_transaction_is_open_while_payouts_are_fetched`, `test_a_mismatch_is_alerted_when_it_changes_not_every_day`. |
| F8 fees never checked | MEDIUM | **FIXED** `1bf4226`. gross = gift total was already enforced; net = gross - fee is enforced by `PayoutLine` and the table CHECK. A `fee` line counts only when billed separately; otherwise an officer acknowledges it. A charge whose fee differs from `fee_for` at `fee_rate_for(method, …)` (Visa/Mastercard/Discover cards and bank; not Amex/others) is **flagged** (`LineMatch.fee_differs`, `PayoutVerdict.fee_flags`, shown by `payout_verdict`), not a mismatch: the line does not carry the card's country, so an international card would always be a false alarm. m `test_a_charge_whose_fee_is_not_the_expected_rates_is_flagged_but_still_matches`, `test_each_way_a_line_can_be_off`. |
| F9 indistinguishable fees; under 500 | LOW | **FIXED** `1bf4226`. `is_clean` needs `RATE_CHECK_MIN_CENTS`; a fee equal at the entered and standard rate is not judged. r `test_an_unclean_gift_is_never_judged[under-500]`, `test_a_gift_of_exactly_the_minimum_is_clean`, `test_a_fee_that_cannot_tell_the_rates_apart_is_never_judged`, rdb `test_a_gift_under_the_minimum_never_verifies`. |
| F10 approval day | LOW | **FIXED** `1bf4226`. Judged only from the day after `approved_on` (church zone). r `test_a_payment_made_on_the_approval_day_is_not_judged`. |
| F11 re-check after status change untested (removal 15) | LOW | **FIXED** pay `test_a_matched_payout_that_later_fails_is_checked_again`. |
| F12 `LINE_LINK_WRONG` conditions untested (removals 20, 23, 24) | LOW | **FIXED** sc `test_a_row_changed_behind_the_programs_back_is_found[_gift_total_changed, _adjustment_amount_changed, _charge_line_recategorised]`. |
| F13 no `payment_ref` | LOW | **FIXED** every correction line must name its payment (`NO_PAYMENT`); a return is found by its payment only. m `test_a_correction_line_that_names_no_payment_is_a_mismatch[*]`, `test_a_return_is_found_by_its_payment`. |
| F14 re-check line sets | LOW | **FIXED** a matched, unchanged payout is skipped only if the processor still reports exactly the recorded lines. pay `test_a_matched_payout_whose_lines_the_processor_now_reports_differently_is_rechecked`. |
| F15 assert the identity | LOW | **FIXED** totals v2 add `linked_fee_cents` and `unlinked_net_cents`; sign-off refuses unless `sum(gross_by_fund) - linked_fee + unlinked_net == payout_cents`. so `test_a_month_whose_lines_do_not_add_up_is_not_signed`, `test_a_matched_month_is_signed_with_its_totals`. |
| F16 notes | LOW | **FIXED** the untrue comment is gone; `reconcile.md` §8 points here; this note states what each rule does. |

### Gaps, decisions, contract members, markers

| Item | Result |
|---|---|
| Gap 32 `rate_check_payments`, `last_counted_payment_ref` | **FIXED**: a match counts only if its insert is new; the old "created after `updated_at`" heuristic is gone. rdb `test_the_same_payment_counts_once_even_after_a_new_decision`. |
| Gap 33 `REFUND_FAILURE` | **FIXED**: matched to `refund_reversal` by the refund id; a positive `REFUND` is no longer read as a failed refund. m `test_a_failed_refund_is_its_own_line_with_money_coming_back`. |
| Gap 34 / D8 `acknowledge_line` | **FIXED**: code, sealed note (non-empty), by (active user), once (checked, and the 0002 trigger), never a charge line, never in a signed month, never a line already explained, a payout's own line only for a payout that never arrived and only as `payout_failed`, and refused while the stored verdict differs from what the rows show (the processor changed its report: pull first). The payout is then re-judged from its rows without counting as a pull. ack (12 tests). |
| Gap 35 `record_rate_applied` | **FIXED** (`not_applied -> applied` only; no future date; row locked). r `test_applying_moves_not_applied_to_applied_once`, rdb `test_an_officer_records_the_application`. |
| Gap 37 every non-pending account | **FIXED** for the pull and the self-check (`accounts_to_visit`, `provider_for_account`). pay `test_a_replaced_account_is_still_pulled`, sc `test_a_replaced_accounts_payouts_are_still_compared_a_pending_ones_not`. P04 has not built `accounts_to_visit` yet: rs `test_the_stack_as_wired_pulls_payouts` is xfail. |
| D13 `deposit_lines` | **FIXED**: lines with gift's (or the adjusted gift's) fund and giver, `acknowledged`; NotFound for another church's payout. ack `test_deposit_lines_name_the_fund_and_giver_of_each_line`. |
| R1 self-check counts | **FIXED**: `event_failed` (P07's `failed` events), `item_set_aside` (any package), `payout_reopened` (unanswered), `payout_mismatch` (quiet: alerted once when it changed), plus the existing `adjustments_exceed_gift` (the per-gift limit on the sum of corrections, ledger M6; removal 25 caught). sc `test_what_waits_for_a_person_is_counted_every_day`, `test_corrections_adding_up_to_more_than_the_gift_are_found_once_settled`. |
| R2 in the pull | **FIXED**: a payout or account that fails is counted in `stuck_items` (`StuckKind.PAYOUT`; accounts as `account:<id>`), alerted on the first failure (`deposit_mismatch`) and once when set aside (`item_set_aside`), skipped once set aside, resolved when it works again. pay `test_one_payout_that_cannot_be_listed_does_not_stop_the_others`, `test_a_payout_refused_again_and_again_is_set_aside_once_and_skipped`, `test_an_account_that_cannot_be_read_is_counted_and_set_aside`, `test_a_month_signed_while_the_pull_runs_loses_only_that_payout`. |
| R5 | **FIXED** in the pull and the self-check (it called the processor inside its transaction). sc `test_no_transaction_is_open_while_the_processor_is_called`. |
| Policy through `TenancyApi.get_policy` | **FIXED**: zone, policy and fee rates come from `TenancyApi` (`get_settings`/`get_policy`); `repository.church` removed. |
| Resealer for both `ack_note_sealed` columns | **DONE, but it re-seals nothing** (`reconcile/resealer.py`, `AckNoteResealer`): migration 0002 makes both columns write-once, so the database refuses any re-seal. See 3.3. ack `test_the_resealer_covers_both_note_columns_and_the_database_keeps_them_write_once`. |
| `# FIX-PHASE(reconcile)` in `reconcile/service.py` | **Removed.** |
| `# FIX-PHASE(reconcile)` in `vault/rotation.py:61` | **Left** (not my file): the integrator wires `AckNoteResealer()` into `reseal_all` and, given 3.3, should move these two columns to the append-only list in that docstring or change the schema. |

## 2. Removal proofs (R7)

Each protection was removed by one textual change in a scratch copy of `giving/`
(`remove.py`), the whole P08 suite was run (unit, property, integration; stops at the first
failure), and the file restored. 72 removals (71 in the full run, plus the tie-break added
after it); two survived the first run and one pattern needed re-spelling after formatting,
all three re-run after the fixes: **all caught**. The table names the first test
that failed.

| Removed | Caught by |
|---|---|
| F1 status change recorded and alerted | ack `test_a_status_change_is_acknowledged_once` |
| F1 `payout.reopened` audited | pay `test_a_payout_that_fails_after_its_month_is_signed_is_flagged` |
| F1 a change recorded once (first run: **survived**; test extended) | same |
| F1 latest change by write order (tie on time) | same, and repo `test_the_latest_status_change_is_…` (four runs, all caught) |
| F1 self-check compares status | sc `test_a_signed_months_payout_whose_status_differs_is_found` |
| F2 own amount / once within a payout / once across payouts (SQL) / refunds not explained | m `…one_charge_of_its_own_amount_once` ×2, pay `…in_the_database`, m `test_each_way_a_line_can_be_off` |
| F3 row lock | rdb `test_a_match_and_a_mismatch_at_the_same_time_never_lose_the_alarm` |
| F4 failed payout / amount / once / not itself | m `test_a_payout_reversal_is_explained_by_a_failed_payout_of_ours_once` (×4) |
| F4 known by its latest status | ack `test_a_signed_months_payout_that_failed_explains_its_money_sent_again` |
| F5 pulled after settling / every payout of the month / the settle day / unchanged payout marked seen / acknowledgement not a pull | ack `…not_taken_for_a_pull`, so `test_every_payout_of_the_month_…`, ack `…not_taken_for_a_pull`, ack `test_an_acknowledged_reserve_…`, ack `…not_taken_for_a_pull` |
| F6 lock before totals | so `test_the_payouts_lock_is_taken_before_the_totals_are_read` |
| F7 cap / alert on change / no transaction in pull / in self-check | pay `…capped`, pay `…not_every_day`, pay `…while_payouts_are_fetched`, sc `…while_the_processor_is_called` |
| F8 fee line / fee flag / brands compared | m `test_a_payout_of_every_line_type_…`, m `…flagged_but_still_matches` ×2 |
| F9 minimum / same fee; F10 approval day | r `…[under-500]`, r `…cannot_tell_the_rates_apart…`, r `…on_the_approval_day…` |
| F13 payment named; F14 line set; F15 identity | m `…names_no_payment…[refund]`, pay `…reports_differently_is_rechecked`, so `…do_not_add_up…` |
| Review removal 15 (status in the skip) | pay `test_a_matched_payout_that_later_fails_is_checked_again` |
| Review removals 20, 23, 24 (first run of 24: **survived**; new tamper case) , 25 | sc `…[_gift_total_changed]`, `…[_adjustment_amount_changed]`, `…[_charge_line_recategorised]`, sc `test_corrections_adding_up_…` |
| Gap 32 counted once; 33 refund failure; 35 once, future date; 37 pull, self-check | rdb `…counts_once…`, m `test_a_payout_of_every_line_type_…`, r `test_applying_…` ×2, pay `test_a_replaced_account_is_still_pulled`, sc `test_a_replaced_accounts_…` |
| R2 isolate payout / skip set-aside payout / skip set-aside account / alert first failure only / isolate account / resolve | pay `test_a_payout_in_a_signed_month_is_refused_and_alerted`, `…set_aside_once_and_skipped` ×2, `…cannot_be_read_is_counted_and_set_aside` ×2, `…cannot_be_listed_does_not_stop_the_others` |
| R1 failed events / set-aside items / unanswered changes / mismatch quiet | sc `test_what_waits_for_a_person_…`, sc same, pay `…fails_after_its_month_is_signed…`, sc `test_what_waits_…` |
| Acknowledgement: charge (matching), changed line, true own line, charge (service), note, once (clear refusal), active user, signed month (clear refusal), "pull again", only never-arrived payout line, only `payout_failed`, already explained, database refusal → Conflict | m ×3, ack `test_an_acknowledgement_is_refused_when_it_should_be` ×4, ack `…signed_months_line…`, ack `…pulled_again_first`, ack `…payout_that_arrived…` ×2, ack `…only_as_payout_failed`, ack `test_the_database_refusal_becomes_a_conflict` |
| Status change: note, user, once; `deposit_lines` church | ack `test_a_status_change_is_acknowledged_once` ×3, ack `test_deposit_lines_…` |

"Once" for a line and "never in a signed month" are also enforced by the 0002/0001 triggers;
the code's own checks stay because they give a plain message, and the tests assert the
message (removing either check changes it, which the tests catch).

## 3. Shared problems (not edited; someone else must act)

1. **No column for "last payout pull" (F5).** The brief said to stop and say so. I used
   `payouts.updated_at` as "last seen by a pull". Limit: a church with **no payout at all**
   since the month ended cannot sign that month until some payout is pulled (it over-refuses;
   it never under-refuses). Fix (schema owner): a `payout_pulls (tenant_id, account_id,
   finished_at)` table or `provider_accounts.payouts_pulled_at`, written by P08.
2. **No contract member to acknowledge a `payout_status_changes` row.** The table has
   acknowledgement columns and the resealer list names its note, but `ReconcileApi` has only
   `acknowledge_line`. I added `Reconciler.acknowledge_status_change(conn, change_id, *, code,
   note_sealed, by, at) -> PayoutId` (same rules as a line); contracts should gain it, and
   `AUDIT_ACTIONS` an action (or reuse `acknowledge_deposit_line` with a `change_id` key).
3. **The acknowledgement notes cannot be re-sealed.** `payout_lines_ack_guard` and
   `payout_status_changes_guard` refuse any change to a set `ack_note_sealed`. Either list
   both columns with the append-only ones in `vault/rotation.py` (old seal keys stay needed),
   or allow a re-wrap of the same note in the guards (as `tenant_keys` does) and I will write
   a compare-and-swap resealer.
4. **Who writes `acknowledge_deposit_line`.** `AUDIT_ACTIONS` names `reconcile` as its writer;
   the `acknowledge_line` docstring says the caller (I1, after `decide`) writes it, and
   `acknowledge_line` takes a `UserId`, not the `Principal` an audit entry needs. I followed
   the docstring (P08 does not write it). One of the two should change.
5. **Wiring map and `real_stack.py` construct `Reconciler` without `audit=` and `tenancy=`.**
   Both are keyword arguments defaulting to `giving.audit.audit` and `giving.tenancy.Tenancy()`,
   so nothing breaks; the map and fixture should pass `audit=audit, tenancy=tenancy`.
6. **P04:** `DefaultProviderFactory.accounts_to_visit`, `FakeProvider.fail_payout` and
   `add_reserve` are not built: three real-stack tests are `xfail(strict=True, reason="needs
   providers fix …")`; unmark after P04 merges. P04 must map Stripe's `payout_reversal` to
   `PAYOUT_REVERSAL` with `source_ref` = the failed payout's id, reserves to `RESERVE`, failed
   refunds to `REFUND_FAILURE` with the `re_` id, set `payment_ref` on every correction line
   (refund, refund failure, dispute, dispute reversal, return), and set
   `fee_billed_separately` on lump fee lines.
7. **`ready_church`'s officer** has a fixture identity the stack's vault cannot open, so the
   real outbox fails on any officer alert; `rs` re-seals the officer's identity with the
   stack's vault in its own test. The real outbox also does not yet fall back to the contact
   address when there is no active officer (P11's fix).
8. **P05's `start`** currently calls tenancy with the wrong arguments (in flux), so the
   real-stack gift is recorded with the real ledger directly, not through checkout.
9. **Change log**: ENGINEERING-STANDARDS 3.3 item 10 wants a `CHANGELOG.md` entry; it is a
   shared file, so the integrator writes it ("deposits: acknowledgements, reopened payouts,
   sign-off after a pull").

## 4. What other packages must now know

- **I1 (jobs):** `pull_payouts` no longer raises `SwitchedOff`; run it for every church from
  `churches_for_jobs(charging=False)`. Run it before offering sign-off, and expect
  `Conflict("payouts must be pulled once the month has settled")` until a pull ran a day after
  month end (church zone). Show `payout_verdict(...).fee_flags` on the deposits page.
- **I1 (pages):** `acknowledge_line` after `decide` allows `ACKNOWLEDGE_DEPOSIT_LINE` (fresh
  code), with the note sealed under `SealPurpose.AUDIT_REASON_NOTE`, audit in the same
  transaction; `acknowledge_status_change` likewise; `record_rate_applied` after
  `MANAGE_SETTINGS`.
- **P07:** `observe_payment_fee` now locks `rate_check`; call it in the event's own
  transaction, not across a processor call. Repeats are harmless (each payment counts once).
- **P10 (deposits):** `deposit_lines(conn, payout_id)` raises `NotFound` for another church's
  payout; `fund_id`/`giver_id` are `None` for lines that are no gift's.
- **P11:** alerts P08 queues: `deposit_mismatch` (subject: payout id, a payout reference, or a
  processor account id), `item_set_aside` (payout reference or account id), `payout_reopened`
  (payout id), `rate_mismatch` and `self_check_failed` (church id).
- **Totals JSON** of a sign-off is now `version: 2` (adds `linked_fee_cents`,
  `unlinked_net_cents`).

## 5. Check results

Final `bash scripts/check.sh` on the last code commit (`9cbd61e`; this note changes no code),
against a fresh PostgreSQL 16 (port 55508): ruff clean, ruff format clean (351 files), mypy
--strict clean (117 files), bandit clean, pip-audit no known vulnerabilities; **3439 passed,
3 xfailed** (the three P04-dependent real-stack tests); coverage **100% line and branch**
(9702 statements, 2314 branches), core/ and db/ 100%. "All checks passed."

(An earlier run against the same server reused its roles and so missed one line of
`db/bootstrap.py` that only runs when the roles do not exist yet; with the roles dropped the
run above covers it. Not a P08 matter.)

P08's own suite: 170 passed, 3 xfailed, `giving.reconcile` 100% line and branch from its own
tests alone.
