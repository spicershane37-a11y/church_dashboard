# Fix phase: P06 scheduler, hand-back

Builder: one Claude Opus 5.5 session, 2026-12-06, worktree branch
`worktree-agent-a4e32d702f253eefd`, started from `9433a1f` (the branch had no commits of its
own and was clean; it was reset to that commit). Not pushed, merged, rebased, no pull
request. Inputs: `fix-phase-brief-per-package.md` (P06), `DECISIONS-AFTER-REVIEW.md`,
`reviews/scheduler.md`, `fix-foundations.md`, `package-contracts.md`, `contract-gaps.md`
items 15, 22-31, ENGINEERING-STANDARDS 3.3. Throwaway PostgreSQL 16 on port 55506, data
in `/tmp/fix-scheduler-pg`; removal experiments in the session scratchpad
(`fix-scheduler/mut/`, script `fix-scheduler/mutate.py`).

Commits: `7549f04` (test harness on the real neighbours), `85f5834` (L3, L4, L5), `d4ae07f`
(B1, H1, M1-M3, L1, L2, L6, R1, R2, the FIX-PHASE markers), `b03775b` (tests for the new
rules, removal gaps, real stack), and this note.

## 1. The work list

### Findings (reviews/scheduler.md)

| Item | Sev | State | Commit | Tests |
|---|---|---|---|---|
| B1 skew becomes a second charge | BLOCKER | FIXED: lookup with `created_after = started_at - LOOKUP_SLACK` (48 h); `NEVER_CONFIRMED` = attempt `not_sent`, gift `failed` (`outcome_never_confirmed`), no retry ever, `gift_not_confirmed` to the giver, `outcome_never_confirmed` alert; the schedule goes on. The stand-in processor now filters `created_after` by its own clock, which can be set apart from ours. | d4ae07f, 7549f04 | `test_a_lookup_finds_the_payment_whatever_the_clock_skew` (our clock 2 min fast, 5 h fast, 5 h slow, 47 h fast), `test_not_found_after_the_window_is_never_confirmed_and_never_charged_again`, crash suite |
| H1 past run dates catch up | HIGH | FIXED: `run_day` refuses any date but `local_date(clock.now(), zone)`; lateness and the ceiling from that day | d4ae07f | `test_a_run_is_for_the_churchs_today_only` (-21, -1, +1), `test_three_weeks_without_a_run_charge_only_the_latest_date`, `test_the_ceiling_is_per_real_day_across_every_run_of_the_day` |
| M1 retries without age limit | MEDIUM | FIXED: no retry date past `due_date + RETRY_EXPIRES_AFTER` (else final, alerted); failed gifts still waiting past it are cancelled `retry_expired`, giver `gift_skipped`, officers `gift_failed_final`. A retry may still be made on day 10; it expires from day 11. | d4ae07f | `test_a_retry_is_never_charged_a_month_late_after_a_switch_off` (the review's demo), `test_a_retry_date_is_never_set_past_the_limit`, `test_a_retry_refused_unsent_past_the_limit_is_final`, `test_a_late_failure_never_sets_a_retry_past_its_limit` |
| M2 live run losing its lock | MEDIUM | FIXED: answers written only while the attempt is `started`; every item locks the run's row (`for update`) and stops the run if it was closed; `finish_run` never reopens a closed row; the resolver alerts any scheduled gift `unknown` with nothing open | d4ae07f | `test_a_live_run_whose_row_is_closed_under_it_writes_nothing_more` (a second run inside run 1's processor call; succeed, timeout, refused), `test_every_kind_of_item_checks_the_run_is_still_open`, `test_each_ending_checks_the_attempt_is_still_unknown` |
| M3 late failures not reported | MEDIUM | FIXED in P06: `record_failure` is the single owner (gap 22); `_advance` blocks every schedule on an unusable method, revokes, cancels waiting gifts and emails `payment_method_blocked`; a revoked authorization blocks that schedule and tells the giver. P07 must still call `record_failure` (section 4). | d4ae07f | `test_a_schedule_whose_method_became_unusable_is_blocked_not_charged`, `test_scheduler_late_failure.py` |
| M4 lookup checks untested | MEDIUM | FIXED (tests) | b03775b, d4ae07f | `test_a_found_payment_that_does_not_match_is_never_applied[amount_cents, reference, attempt_reference]`, `test_a_checkout_attempt_started_during_a_run_is_left_alone` |
| L1 erroring resolver item retried for ever | LOW | FIXED: rescheduled (`UNKNOWN_RECHECK`), counted in `stuck_items`, set aside after 5 with one `item_set_aside` alert, skipped; at `NEEDS_PERSON_AFTER` put to a person whatever the error | d4ae07f | `test_an_attempt_that_keeps_failing_is_rescheduled_then_set_aside`, `test_an_old_attempt_that_errors_still_goes_to_a_person`, `test_an_attempt_that_errors_but_was_settled_meanwhile_is_not_touched` |
| L2 orphans only seen by the next run | LOW | FIXED: the resolver marks saved-charge attempts `started` for over an hour `unknown`, for every church it is called for (suspended and closed too: it never replays for them, D28) | d4ae07f | `test_an_attempt_a_dead_run_left_started_is_found_by_the_resolver`, `test_a_suspended_church_is_resolved_but_never_replayed`, `test_a_charge_that_never_left_is_replayed_when_the_resolver_finds_it_in_time` |
| L3 start dates off the rule | LOW | FIXED: `calendar.check_start_on_rule`, on create and change | 85f5834 | `test_a_schedule_that_does_not_add_up_is_refused`, `..._accepted`, `test_changes_that_do_not_fit_are_refused` |
| L4 no bound on start or amount | LOW | FIXED: start from today and within 366 days; amount within `Limits` | 85f5834 | same |
| L5 raw DB error on resume/change | LOW | FIXED: `Conflict` for a blocked/removed method or an ended authorization | 85f5834 | `test_resume_or_change_onto_a_method_that_cannot_be_used_is_a_conflict`, `test_resume_after_the_authorization_ended_is_a_conflict` |
| L6 synchronous answer unchecked | LOW | FIXED: a success is read back with `fetch_payment`; amount, gift and attempt must match, else the attempt stays `unknown` for a person (never applied); if it cannot be read it stays `unknown` for the resolver | d4ae07f | `test_a_payment_read_back_that_is_not_the_one_asked_for_goes_to_a_person`, `test_a_payment_that_cannot_be_read_back_is_left_unknown_for_the_resolver`, `test_a_replay_whose_payment_is_not_the_one_asked_for_goes_to_a_person` |
| L7 crash hook name | LOW | FIXED: the `create_gift` kill point now fires after the insert | 7549f04 | crash suite `after_gift_before_attempt` |
| L8 one schedule per loop | LOW | FIXED for every test written or changed here (at least two schedules; resolver tests run a bystander in every run). A few untouched schedule-life tests still set up one. | b03775b | |

### Gaps and decisions

| Item | State |
|---|---|
| Gap 22 `record_failure` | FIXED: savepoint (a refusal is alerted `gift_failed_final`, the caller's move stands), removed methods not re-marked, counts `failed` + `requires_action`, capped retry; one-time gifts told and alerted, never retried. Tests in `test_scheduler_late_failure.py`. |
| Gap 23 `change_schedule` | Uses `contracts.scheduler.ScheduleChange`; docstring updated; Conflict and date rules per the contract. |
| Gap 15 `set_setup_checkout` | Unchanged; new test `test_a_schedule_names_its_set_up_page_once` on the real stack. |
| Gap 28 ceiling | Per real day, all runs and retries; `test_the_ceiling_is_per_real_day_across_every_run_of_the_day`. |
| Gap 29 unlock | Uses the contract's `ADVISORY_UNLOCK`; local copy removed. No pooler (section 4). |
| Gap 31 | Documented in `repository.orphaned_attempts` and the resolver: only saved charges are the resolver's. |
| D35 switched-off days | Skipped for good; `gift_skipped` to each giver and `gift_skipped` alert per (schedule, date). `test_an_off_switch_...`, `test_weekly_dates_missed_while_switched_off_are_each_told_once`. |
| R1 final failures | Every failure not retried alerts `gift_failed_final` (no-retry code, retries used up, blocking code, cap, expiry, cancelled retry, record_failure refusal). |
| R2 isolation | Every item of the run (orphans, expiries, waiting, retries, due, switched-off skips) and of the resolver in its own transaction; `GivingError` and database errors counted in `stuck_items`, set aside after 5, alerted once. Programming errors (other exceptions) still fail the run loudly, as before, so a bug is not hidden. |
| PaymentFacts | `succeeded_at`/`payment_created_at`/`amount_cents` from the processor's `PaymentState` (`succeeded_at`, else its `created_at`), never our clock. `test_a_gift_is_dated_and_valued_by_the_processor_never_by_our_clock`. |
| FIX-PHASE(scheduler) markers | All three removed (charging x2, resolver). |

### Removals that survived the review

M2, M3, M4, M5: tests added (killed below). M6 (`waiting_gifts` open-attempt clause), M7
(re-check fee comparison), M12 (blocking cancels waiting gifts): each layer now has its own
test. M9 (clearing `next_attempt_on` on a blocking failure): **deleted** as redundant: on
every path that reaches it the gift has no retry date (a new gift has none; a retry's is
cleared before its attempt; a late failure comes after `processing`), so it was a no-op.
M11 (the resolver's not-sent bound): **deleted with the path**: the resolver no longer
retries anything (decision 2); the run's own bound for refused-unsent charges is tested by
`test_a_gift_never_sent_too_many_times_is_given_up`.

## 2. Proofs by removal

One textual change each in a scratch copy, the named test run, file restored
(`fix-scheduler/mutate.py`). All 37 were caught:

lookup slack 48 h (-> 1 min, the old code); never-confirmed is final; giver told
(gift_not_confirmed); only today; at most 3 days late; skipped dates told; expired retries
cancelled; retry date capped; write only while started; each item checks the run; closed run
never reopened; stranded unknown alerted; unusable method blocked with email (M3); record_failure
savepoint; removed method stays removed; lookup amount; lookup gift reference; lookup attempt
reference; orphans saved charges only; resolver orphan age floor; resolver orphan sweep;
erroring attempt rescheduled; old erroring attempt to a person; resolver set-aside skipped; run
set-aside skipped; run isolates database errors; final failure alerted; start on the rule; start
within a year; amount limits; Conflict on unusable method; synchronous success checked;
processor time never our clock; waiting: no open attempt (M6); re-check covered fee (M7);
blocking cancels waiting (M12); run not-sent bound.

## 3. Tests now on the real neighbours (R6)

`tests/integration/scheduler/harness.py` builds every world with `build_real_stack` and
`ready_church`: the real `Tenancy`, `Givers` (givers, customers and methods saved through
them), `Ledger` (authorizations, funds, every move; wrapped only to add kill points) and
`Outbox`. The only stand-in is the processor (`ScriptedProvider`, standing in for Stripe so
the crash and timing scripts are possible): it keeps idempotency keys, refuses a changed
request under the same key, answers `fetch_payment`, and filters lookups by
`created_after` on its own clock. `test_scheduler_real_stack.py` runs the scheduler on the real
`DefaultProviderFactory` and P04 `FakeProvider` with nothing replaced.

The three-simulated-years test and the crash suite pass on this. The years test now also
asserts no skipped notices and no alerts; the crash suite accepts, for a charge that never
left and was first looked at after the window, a gift `failed` / `outcome_never_confirmed`
with no money taken and the giver and officers told (decision 2), never a second charge, and
a new test shows the resolver replays such an attempt once when it runs on time.

## 4. Shared problems (not fixed here; who must)

1. **`ready_church` makes the officer with a placeholder sealed identity** (`insert_user`'s
   `fake_sealed()`), so the real `Outbox` cannot open an officer's address and every officers'
   alert raises `SealedValueDoesNotOpen`. The harness re-seals the officer's identity itself.
   Foundations/integrator: seal a real identity in `ready_church` (or invite through P09).
2. **P11 `Outbox` cannot queue `gift_skipped` or `gift_not_confirmed`** (`_giver_owner` falls
   through to `login_token_id`: `KeyError`). The harness uses a strict stand-in for these two
   kinds only (params, giver recipient, own record, once per key); two real-stack tests are
   `xfail(strict=True, reason="needs notify fix")`. A `KeyError` is not one of the errors the
   run isolates, so until P11's fix a switched-off day fails the run with that error.
3. **P03 `move_gift` ignores `PaymentFacts.succeeded_at` and `amount_cents`** (stores our
   `at`). P06 passes the processor's values (tested on what is passed);
   `test_the_ledger_stores_the_processors_time_of_success` is `xfail(strict=True, reason="needs
   ledger fix")`.
4. **P03 `finish_attempt` allows `unknown -> not_sent`**, so its docstring's "writes only if
   the attempt is still in a state the outcome may follow" does not stop a late run
   overwriting the resolver's attempt. P06 checks `started` itself under a row lock; the
   ledger contract and code should agree.
5. **P04 `FakeProvider.PaymentState` has no `succeeded_at`** yet; P06 falls back to the
   payment's `created_at` (the processor's clock), as the contract allows.
6. P06 still reads `gift_attempts` directly for its row locks (`lock_attempt_status`) because
   `LedgerApi.get_attempt(for_update=True)` is not implemented yet (contract-gaps 25, P03).
7. `CHANGELOG.md` is shared: the integrator should add the scheduler's entry (only today;
   never charged again after a lost answer; retries expire; skipped gifts told).

## 5. What other packages must now know

- **I1:** call `run_day(tid, run_date=local_date(clock.now(), zone))` only; any other date
  raises `InvalidInput`. Call `resolve_unknown` every ~10 minutes for every church from
  `churches_for_jobs(charging=False)` (suspended and closed included): it now also finds what a
  dead run left. No transaction-mode pooler.
- **P07:** after finishing a saved charge's (or a first gift's) attempt `failed` and moving the
  gift, call `scheduler.record_failure(conn, gift, attempt, code, at=)` in the same
  transaction, and nothing else: it emails, retries, blocks method and schedules and emails
  `payment_method_blocked`, all in a savepoint. Remove `_after_recurring_failure`.
- **P11:** the scheduler queues `gift_skipped` (giver: schedule_id, day), `gift_not_confirmed`
  (giver: gift_id, attempt_id) and officer alerts `gift_skipped`, `gift_failed_final`,
  `outcome_never_confirmed`, `unknown_needs_person` (subject an attempt, or a gift when stranded),
  `item_set_aside`, `daily_ceiling_reached`.
- **P05:** `create_pending_schedule` now refuses a start off the rule, more than 366 days
  ahead, or an amount outside `Limits` (P05's own rules already match).
- `MAX_DAYS_LATE` now comes from `contracts.scheduler` (the runner's copy is gone);
  `ResolveReport.not_sent` is now `never_confirmed`, with `orphans` and `stranded` added.

## 6. Check results

`bash scripts/check.sh` on a fresh PostgreSQL 16 cluster, at `b03775b` plus this note: ruff,
ruff format, mypy --strict (116 files), bandit: clean; pip-audit: no known vulnerabilities;
**3435 passed, 3 xfailed** (the three `xfail(strict=True)` for P03 and P11, section 4);
coverage **100% line and branch** (9589 statements, 2296 branches); core/ and db/ 100%.
The scheduler package alone: 1077 statements, 260 branches, 100%, 222 tests + 3 xfail.
(A run on a re-used cluster showed `db/bootstrap.py:38` uncovered only because the roles
already existed; on a fresh cluster it is covered.)
