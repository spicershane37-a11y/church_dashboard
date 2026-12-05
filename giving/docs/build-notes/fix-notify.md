# Fix phase: P11 notify (messages and statements), hand-back

Builder: the notify fix session, 2026-12-06, on branch `worktree-agent-a7ac4adcf4e25815c`
(from `9433a1f`; not pushed, no pull request). Inputs: `fix-phase-brief-per-package.md`
(P11 section), `DECISIONS-AFTER-REVIEW.md`, `reviews/notify.md`, `fix-foundations.md`,
`docs/dev/package-contracts.md`, `contract-gaps.md` (items 4, 6, 40, 75-81), PLAN 4.4/4.5,
ENGINEERING-STANDARDS 3.3. Only `src/giving/notify/` and `tests/{unit,integration}/notify/`
were changed, plus this note.

Commits: `61c1442` (the fixes), `d03077f` (tests; officer isolation), `bfa6783` (mypy proves
the contracts are met), `6bb778f`, `f4eb004` (two tests that close surviving removals), and
the commit adding this note.

## 1. The work list

Test files: `U-T` = `tests/unit/notify/test_notify_templates.py`, `U-P` =
`test_notify_params.py`; `I-D/I-O/I-S` = `tests/integration/notify/test_notify_{delivery,
outbox,statements}.py`; `I-SC` = `test_notify_send_checks.py`; `I-SF` =
`test_notify_statement_fixes.py`; `I-RS` = `test_notify_real_stack.py`.

### Findings

| Item | Sev | Status | What was done; test |
|---|---|---|---|
| N1 queued statement not corrected | HIGH | FIXED `61c1442` | `reissue_for_giver` re-makes every year with any version, queued or sent; a replaced version's queued email is cancelled at once (`skip locked`), and again by delivery under the lock if a worker held it. I-SF `test_a_refund_while_the_statement_is_queued_is_corrected_before_it_goes` (E2); I-S `test_a_version_replaced_while_its_email_is_being_sent_is_cancelled_by_the_sender` |
| N2 statements before bank gifts settle | HIGH | FIXED `61c1442` | `issue_year`/`run_year` refuse (`Conflict`) while `LedgerApi.unsettled_gifts_in_year` is not zero; `reissue_all` (the daily job) re-makes every year that has statements for every giver, so a gift that succeeds into an issued year re-issues it, also for a giver who had none. I-SF `test_statements_wait_while_a_gift_of_the_year_has_not_settled`, `test_a_gift_that_succeeds_into_an_issued_year_re_issues_it`; I-RS `test_statements_wait_for_a_bank_gift_still_processing_on_the_real_ledger` |
| N3 rerun/delivery race | MEDIUM | FIXED `61c1442`, `6bb778f` | `LockName.STATEMENT` per (giver, year) (`repo.lock_statement`) in `prepare`, delivery's `_statement`, `mark_printed`, `resend_statement`; versions re-read under it. I-SF `test_a_re_make_and_a_delivery_of_the_same_year_never_send_two_statements` (E9), `test_a_re_make_waits_while_a_sender_holds_the_year` |
| N4 given-up statement never re-sent | MEDIUM | FIXED `61c1442` | Delivery alerts `STATEMENT_UNSENT` (subject the statement id); the next `issue_year`/re-issue queues it again with `:t<n>` in the key (`Outbox.queue_again`); `resend_statement` (gap 77). I-SF `test_a_statement_email_given_up_is_alerted_and_queued_again`, resend tests |
| N5 address changed after queueing | MEDIUM | FIXED `61c1442` | At send, the giver's current address is opened and compared; if changed, the row is cancelled (`address_changed`) and the email queued again (`:a<n>`) to the new address, so each row records the address it went to (the program may not update `recipient_sealed`, see section 3). A sign-in link is only cancelled. I-SC `test_a_giver_who_changed_address_after_queueing_gets_it_at_the_new_one`, `test_a_sign_in_link_to_a_changed_address_is_cancelled_not_sent_anywhere` |
| N6 erased giver still mailed | MEDIUM | FIXED (part shared) `61c1442` | Cancelled at send (`giver_erased`) and parameters wiped; `Outbox.forget_giver(conn, giver_id, vault=)` cancels and wipes every queued email about the giver (I1 calls it with `erase`). `recipient_sealed` cannot be wiped: section 3. I-SC erased tests; I-RS `test_a_giver_erased_by_p02_is_sent_nothing_queued_before` |
| N7 one row stops all mail | MEDIUM | FIXED `61c1442` | Render and send in a savepoint; any exception rolled back to it, counted in `stuck_items` (`OUTBOX_EMAIL`, code = class name), retried with a doubling wait, given up and set aside after `MAX_TRIES` (5), alerted (R1). I-SC `test_a_row_that_raises_anything_does_not_stop_the_rows_behind_it` (E6), `test_a_database_error_in_one_row_leaves_the_transaction_usable`, `test_a_row_that_keeps_failing_is_set_aside_and_alerted`; I-D sender failing with four exception types |
| N8 id spelling | MEDIUM | FIXED (contract) + `61c1442` | `canonical_params` writes every id lower case before the key, the owner checks and sealing. U-P `test_ids_are_written_in_their_one_spelling`; I-O `test_an_id_in_upper_case_is_the_same_email` |
| N9 statement vs totals meaning | MEDIUM | FIXED (D11) `d03077f` | The PLAN 6.7 set runs on the real ledger: each statement equals `LedgerApi.statement_lines`; the year's statements equal `totals_by_fund` until a correction is recorded in a later year, then differ by exactly it. I-RS `test_the_plan_statement_set_against_the_real_ledger` |
| N10 print/email race | LOW | FIXED `61c1442` | `sent_at` read from the locked versions; a `False` from `mark_statement_sent` cancels (`statement_already_sent`); marking happens in the sending savepoint. I-SF `test_a_print_and_an_email_never_both_go_out` |
| N11 `:` in `_CODE` | LOW | FIXED | U-P `test_a_subject_with_a_colon_is_refused_before_it_can_break_the_callers_transaction` |
| N12 authorization re-checked at send | LOW | FIXED | cancel `authorization_replaced`. I-SC `test_a_confirmation_whose_authorization_was_replaced_is_cancelled` |
| N13 `mark_printed` church check | LOW | FIXED | `current_church` first. I-S `test_printing_is_refused_from_a_transaction_of_no_one_church`. Removal survives: row security already hides every statement outside a church transaction (section 2) |
| N14 one giver per transaction | LOW | FIXED | Each giver in a savepoint (`run_year`, `reissue_all`) or its own transaction (`issue_year_in_turns`); failure recorded (`STATEMENT`, `<giver>:<year>`), alerted `STATEMENT_UNSENT`, run continues, resolved on success. I-SF `test_one_givers_failure_does_not_stop_the_year[False/True]`, `test_a_failure_whose_alert_also_fails_is_still_recorded` |
| N15 receipt wording | LOW | FIXED | Opens with `tenants.display_name` (via `TenancyApi.get_tenant`), "Paid by: bank/card", never "online": a gift with no method is given up (`method_unknown`). U-T receipt tests; I-SC `test_the_receipt_opens_with_the_churchs_common_name` |
| N16 `Resealer` | LOW | FIXED (params only) | `OutboxParamsResealer` (compare and swap; unopenable values skipped, counted, left out of later batches so `reseal_all` ends). `recipient_sealed` is append-only by schema. I-RS resealer tests with P02's real rotation |

### Gaps, decisions, markers, contract members

| Item | Status | Where; test |
|---|---|---|
| Gap 4: `Outbox` is the `EnqueueEmail` | FIXED | exported; mypy proves it meets the Protocol (`notify/__init__.py`) |
| Gap 6: links through `SlugLookup` | FIXED | `deps.py` uses `contracts.email.SlugLookup`; I-RS uses `PoolSlugs` |
| Gap 75 / D27: no officer, contact address, recorded | FIXED | key `...:contact`; no contact either: `stuck_items` `no_recipient`. An officer whose identity will not open is recorded (`address_unreadable`) and passed over; none readable, the contact. I-O three tests |
| Gap 77: `STATEMENT_RESEND`, `resend_statement` | FIXED | checks the audit entry is `resend_statement` naming this statement; sends the latest version. I-SF three tests |
| Gap 78: `reissue_for_giver` the daily call | FIXED | plus `reissue_all` for the whole church (I1's daily job) |
| D17: chain head on every officer email; weekly digest | FIXED | `head_line` on alert, monthly summary, operator notice, digest (read at send); `queue_weekly_digest(..., audit=)` writes `audit.head_sent`; `iso_week`. U-T, I-SC, I-SF, I-RS (real audit writer accepts it) |
| R1: delivery alerts a given-up email | FIXED | `ITEM_SET_ASIDE` (row id) or `STATEMENT_UNSENT`; officer emails are set aside in `stuck_items` instead (no alert loop). I-D tests |
| R2 | FIXED | N7, N14, officer isolation |
| Templates for the four new kinds | FIXED | `gift_not_confirmed`, `gift_skipped`, `statement_email(copy=True)`, `audit_digest`; all DRAFT, plain, no em dashes (U-T checks every template) |
| Words for the new alert codes | REVIEWED | `ITEM_SET_ASIDE`, `OUTCOME_NEVER_CONFIRMED`, `SIGN_IN_LOCKED`, `STEWARD_GRANTED`, `STATEMENT_UNSENT` reworded |
| D38 card authorization copy | NOTIFY PART FIXED | The wording itself is P05's (`checkout/wording.py`); notify copies it verbatim and now names the card or account (`Paid with: your Visa card ending in 4242.`). P05 must reword the card permission ("It will not keep trying" contradicts the retry rules) |
| `FIX-PHASE(notify)` markers | REMOVED | `outbox.py`, `statements.py` |
| Template versions | | Changed wordings moved to `draft-2` (receipt, both confirmations, the three officer kinds) |

### Removals that survived in the review, closed

M2 (zone year): I-SF `test_the_year_ends_in_the_churchs_zone_not_utc`. M7 (receipt status): I-D
`test_a_receipt_for_a_gift_that_has_not_succeeded_is_given_up_and_alerted` (a processing gift
carrying a date). M11 (giver name cleaned): U-T
`test_a_givers_name_cannot_forge_a_line_on_a_statement`. M16: the N1 test.

## 2. Proofs by removal (R7)

Script `/tmp/claude-0/s/782697927357/scratchpad/fix-notify/mutate.py` on a scratch copy; one
textual removal, the named tests, the file restored. 31 removals; 30 caught:

N1 re-issue only sent years; N1 superseded email not cancelled at once; N2 no settle check; M2
UTC year; N3 no lock when sending; N3 no lock when re-making (first survived; closed by
`6bb778f`); N4 no re-queue; N5 no address compare; N6 erased not cancelled; N6 forget ignores
owner; N6 params not wiped; N7 no catch-all; N7 no savepoint; N8 ids not canonical; N10 result
ignored; N11 colon; N12 authorization not checked; N14 no isolation; N15 "online"; N16 no swap
(the test hangs: `reseal_all` never ends; counted caught); M7; M11; D17 head line; D17 digest
not recorded; D27 no contact fallback; R1 no alert; R2 damaged officer aborts the caller; D14
decision not bound to the statement (first survived; closed by `f4eb004`); gap 77 resend
without its entry; superseded cancelled at send.

**Survives: N13** (`current_church` in `mark_printed`). Row security refuses any statement
outside a church transaction, so the call only orders the error. Kept as the reviewer asked;
the database is the protection.

## 3. Shared problems (not edited; for the integrator or the owner)

1. **`outbox_emails.recipient_sealed` cannot be updated by `giving_app`** (migration 0001 grant
   list). N6's "wipe the address of an erased giver's unsent rows" and N16's resealing of that
   column are impossible without a migration granting `update (recipient_sealed)` (and a
   decision that the column may change). Until then an erased giver's sealed address stays in
   cancelled rows. N5 is done by re-queueing instead.
2. **`ready_church` (`tests/fixtures/real_stack.py`) makes its officer with `fake_sealed()`
   identity**, which no vault opens. On the real stack every officer alert therefore goes to the
   church's contact address (now recorded, not raised). Tests that want the officer's address
   must seal a real identity (I-RS `give_officer_a_real_identity`). Fix with P09's
   `invite_user` (already a `FIX-PHASE(tenancy)` note there).
3. **The real ledger lacks `unsettled_gifts_in_year`** (P03 marker). `issue_year` on the plain
   real stack is `xfail(strict=True, reason="needs ledger fix")` in I-RS; the PLAN 6.7 set runs
   on the real ledger with a narrow `SettledLedger` adding that member per its docstring.
4. **`ChurchProfile` has no display name**; notify uses `TenancyApi.get_tenant().display_name`.
5. **CHANGELOG.md** is shared; no entry written. Suggested: "Statements wait for bank gifts to
   settle, are corrected while queued, and are never sent twice or abandoned; one failing email
   no longer stops the others; officers' emails show the record check."
6. The reconcile self-check should count `stuck_items` that notify sets aside
   (`outbox_email`, `statement`); notify sets every given-up email aside.

## 4. What other packages must now know

- **I1 jobs:** `Delivery.deliver_due` per church; `Statements.issue_year_in_turns(pool, tid,
  year, ...)` in January (refused until settled; run again daily until it passes);
  `Statements.reissue_all(conn, ...)` daily (gap 78; covers refunds, returns, disputes and late
  successes); `queue_weekly_digest(outbox, conn, iso_week(day), audit=audit, ...)` weekly;
  `queue_monthly_summary` monthly; `Outbox.forget_giver` in the transaction of
  `GiversApi.erase`; `OutboxParamsResealer(seal=, open_sealed=)` in the resealer list.
- **Steward re-send:** write the `resend_statement` audit entry (data `statement_id`), then
  `resend_statement(conn, statement_id, audit_seq=that seq, ...)`.
- **`open_statement` decisions** must be bound to `Resource(STATEMENT, tenant, owner_giver_id=
  <giver>, ref=<statement id>)` for `VIEW_OWN_STATEMENTS` or `RESEND_STATEMENT`.
- **Every caller of `enqueue_email`:** ids may be any case; `subject_id` must match
  `[A-Za-z0-9_.-]{1,64}` (no colon). An alert to a church with no readable officer goes to the
  contact address; it is never an exception.
- **`Statements.issue_year` returns an int** (contract); `run_year` returns the `YearReport`.
  `correct_for_giver` is gone (use `reissue_for_giver`).
- **P05:** reword the card authorization (D38).

## 5. Checks

Package tests: 197 passed, 1 xfailed (the strict xfail above); `src/giving/notify/` at 100% line
and branch on its own tests. Full `scripts/check.sh`: see section 6.

## 6. Full check

`bash scripts/check.sh` on a fresh PostgreSQL 16 cluster (port 55511): ruff, ruff format,
mypy --strict (117 files), bandit, pip-audit (no known vulnerabilities): clean. **3457 passed,
1 xfailed** (the strict `needs ledger fix` mark); coverage **100% line and branch** (9742
statements, 2302 branches); core/ and db/ alone 100%. "All checks passed."

(A first run on a cluster reused across many runs reported `db/bootstrap.py` line 38 uncovered:
the roles already existed, so "create role" never ran. A fresh cluster covers it; not a
notify change.)
