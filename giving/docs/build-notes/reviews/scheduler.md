# Review: P06 Scheduler

Reviewer: adversarial review session, 2026-12-05, merged tree on `claude/inspiring-gates-79ar6p`.
Scope: `giving/src/giving/scheduler/`, its tests, and the hand-back `giving/docs/build-notes/scheduler.md`.
Experiments ran in a scratch copy at `/tmp/claude-0/s/782697927357/scratchpad/review-scheduler/giving`
against a throwaway PostgreSQL 16 on port 55406 (data directory under `/tmp`, because the `postgres` user
cannot enter the scratchpad; stopped and deleted afterwards). Demonstration tests:
`/tmp/claude-0/s/782697927357/scratchpad/review-scheduler/tools/test_review_demos.py`; removal script:
`/tmp/claude-0/s/782697927357/scratchpad/review-scheduler/tools/mutate.py`.

## Findings

| ID | Sev | What | Evidence | Fix |
|---|---|---|---|---|
| B1 | BLOCKER | **A 60-second clock skew turns a lost charge into a second charge.** After the replay window the resolver looks the payment up with `created_after = attempt.started_at - 1 min`. `started_at` is our clock; the processor filters on its own `created`. If our clock is more than 60 s fast, the real payment falls outside the filter, the lookup returns `not_found`, `resolve_lookup` returns `NOT_SENT`, and the next run charges again with a new key. This breaks D32's rule that no new key is used while the old one may have worked. Preconditions: the answer was lost, no webhook settled the gift within the window (for example the endpoint or its secret is broken, or the replays kept failing), and our clock is more than 60 s fast. | **Demonstrated** with `test_demo_lookup_misses_a_payment_when_our_clock_is_two_minutes_fast`. A stand-in that honours `created_after` as `StripeProvider.find_payment_for_attempt` does (`stripe_provider.py:276-286`), with its clock 2 minutes behind ours, gave `money taken: 2`. Code: `resolver.py:73` and `resolver.py:237`. The harness's `find_payment_for_attempt` ignores `created_after` (`harness.py` ScriptedProvider), so no test can catch this. Removal M4 (slack set to **-6 h**) still passed every test. | Use a wide slack (for example `started_at - 1 day`). The customer-scoped list filters on the exact attempt reference, so a wide slack costs nothing. Make the harness honour `created_after`, and add a skew test. |
| H1 | HIGH | **A past `run_date` catches up every missed gift and gets a fresh daily ceiling.** `_open` only refuses future dates (`runner.py:169`). `MAX_DAYS_LATE` is measured from `run_date` (`runner.py:332`), not from the church's today, and `day_total` is keyed by `run_date` (`repository.py:387-395`). An integrator loop that "runs the missed days" after an outage therefore charges every skipped date, despite `CATCH_UP_MISSED_GIFTS = False`, and each old date gets a fresh ceiling. | **Demonstrated** with `test_demo_past_run_dates_catch_up_every_missed_gift`. After three weeks with no runs, `run(D)`, `run(D+7)`, `run(D+14)` and `run(D+21)` on day D+21 produced 4 succeeded gifts (Dec 1, 8, 15, 22). The policy allows only Dec 22. | Refuse `run_date < local today - MAX_DAYS_LATE`, or better, refuse any `run_date` other than yesterday or today. Measure lateness against `local_date(clock.now())`. |
| M1 | MEDIUM | **Retries and "never sent" re-tries have no age limit.** Only *waiting* gifts are bounded by `MAX_DAYS_LATE` (`runner.py:385`). A failed gift with a `next_attempt_on` that passed during a switch-off, an outage or a long resolver delay is charged whenever runs resume. This is a silent catch-up, and it can land on the same day as that period's own gift. | **Demonstrated** with `test_demo_a_retry_is_charged_a_month_late_after_a_switch_off`. A Dec 1 soft decline, then 30 days with recurring runs switched off: on Jan 1 both the Dec 1 gift and the Jan 1 gift were charged. | Cancel a retry whose `next_attempt_on` (or whose `due_date`, for a resolver `not_sent`) is more than `MAX_DAYS_LATE` before the run date. Use `not_wanted_at_charge_time` and email the giver. |
| M2 | MEDIUM | **The builder's assumption that every `started` saved-charge attempt belongs to a dead run does not hold.** It fails when a live run loses its lock session (a Postgres restart, a network drop or a pooler) and has run longer than `STALE_RUN_AFTER`. Run 2 closes run 1's row as `abandoned` and marks run 1's in-flight attempt `unknown` (safe in itself). Run 1 then writes its answer without checking the attempt: on a `ProviderError` it moves the attempt `unknown -> not_sent` and leaves the gift `unknown` with nothing open. The resolver only reads `unknown` attempts, and the run only reads `created` or `failed` gifts, so the gift is never looked at again and no person is told. Run 1 also keeps working after its row was closed, and its `_close` overwrites `failed/abandoned`. | **Demonstrated** with `test_demo_live_run_whose_lock_is_lost_leaves_a_gift_stuck_unknown`: the lock backend was killed, the clock moved forward 61 min and a second run started inside run 1's processor call. After a week the gift was still `[(D, 'unknown')]` with attempt `not_sent`. Code: `runner.py:423-432` and `runner.py:433-437` write without re-checking; `repository.py:319-327`. | In `_send`, lock the attempt and write only if it is still `started`; if it is `unknown`, leave it to the resolver. Before each item, check that the run's own row is still `running`, and stop if it was abandoned. Have the resolver alert on any gift in `unknown` with no open attempt. |
| M3 | MEDIUM | **A method blocked by a late failure is never reported to the giver, and its schedules are blocked silently.** P07 (`webhooks/apply.py:371-386`) marks the method `blocked` but does not call `Scheduler.record_failure` or `block_schedules_using`, and queues no `payment_method_blocked`. P06's own path for a method that can no longer be used (`runner.py:263-266`, `_advance`) then sets the schedule `blocked` at its next due date, without revoking the authorization and without an email. The hand-back's section 5 says P07 calls `record_failure` and `block_schedules_using` plus the email; it does neither. P07 also counts retries by `attempt_no`, which includes `not_sent` attempts, while P06 counts failures, so the two retry schedules disagree. | Code reading. `grep PAYMENT_METHOD_BLOCKED src/giving` finds no use outside scheduler, notify and contracts. | P07 should call `Scheduler.record_failure` (the hand-back asks for this). In `_advance`, when the method or authorization can no longer be used, call `block_schedules` and the `payment_method_blocked` email, not just `set_status`. |
| M4 | MEDIUM | **The resolver's lookup checks and the orphan filter are untested.** Removing the `payment.reference == gift` check, the `attempt_reference == attempt` check, or the `kind = 'saved_charge'` filter on orphans (which would turn P05's live checkout attempts `unknown`) passes every test. Only the amount mismatch is tested. | Removals M2, M3, M4 and M5 below. | Add tests: a found payment naming another gift; one naming another attempt; a checkout attempt in `started` during a run is untouched; lookup with skew (B1). |
| L1 | LOW | A resolver item that raises a `GivingError` (for example `NotFound` from `provider_for_account`, or `get_payment_method`) is only counted. Its `next_check_at` is not moved, it is retried on every pass for ever, and it never reaches `needs_person`. | `resolver.py:125-131` | On an error, call `record_unknown_check` with a later time, and alert after `NEEDS_PERSON_AFTER` on age alone. |
| L2 | LOW | Orphans are found only by the next `run_day`. With one run a day, a crashed run's attempt is first seen about 24 h later, past the 20 h window, so it is never replayed and goes straight to lookup. The hand-back tells the integrator to run only `active_tenants`, so a church suspended after a crash keeps a `started` attempt for ever (the resolver ignores `started`). | `runner.py:244-248`; hand-back section 8. | Let the resolver (under the scheduler lock, or with an age floor such as an hour) mark old `started` saved-charge attempts `unknown`; run the sweep for every church. |
| L3 | LOW | Start dates off the rule are accepted for monthly and semimonthly schedules (`calendar.py:493-500`; `schedules.py:264-266`). Monthly on the 15th starting the 14th charges on the 14th and again on the 15th. The same happens with `change_schedule`. | Code; `next_due_date` returns `start_date`, then the next anchor. | Refuse a start date that is not a due date of the rule, or document that P05 must never send one. |
| L4 | LOW | No upper bound on `start_date` or amounts in `create_pending_schedule` or `change_schedule`. A far-future date raises `ValueError`/`OverflowError`, which is not a `GivingError`, at activation. Limits are left entirely to P05 and I1. | `schedules.py:43-49`, `schedules.py:84-98` | Bound `start_date` (for example within a year); check `Limits` here as well. |
| L5 | LOW | Resume or change of a paused schedule whose method P07 blocked raises a raw `psycopg` `RaiseException` (the database rule) instead of `Conflict`. | `schedules.py:179-180`, `285-304`; the database rule quoted in the hand-back's removals 18, 22 and 23. | Check the method status in code first. |
| L6 | LOW | The answer from `charge_saved` is applied unchecked: `ChargeResult` carries no amount or reference (hand-back contract problem 5). A processor answering for the wrong amount goes unnoticed; the lookup path does check. | `charging.py:202-247` | Ask P04 to return amount and metadata; compare as `_look_up` does. |
| L7 | LOW | Crash step `after_gift_before_attempt` crashes **before** the gift insert (the hook is the first line of `FakeLedger.create_gift`), not after it. The effect is the same (one transaction), but the name overstates it. | `harness.py` `create_gift`: `self._maybe_crash("create_gift")` precedes the insert. | Move the hook after the insert, or rename. |
| L8 | LOW | BUILD P06 requires "several schedules in every loop, never just one". By a rough count, 52 of 82 scheduler tests set up at most one schedule. | Count by script over `tests/integration/scheduler` and `tests/crash/scheduler`. | Add a second, unaffected schedule to the single-schedule failure and resolver tests. |

## BUILD.md P06, line by line

| Must do / test | Verdict | Where |
|---|---|---|
| Calendar: 29th to 31st, leap years, zone, clock changes | Done | `calendar.py:503-542`; three-year test with an independent day-by-day oracle |
| Creating due gifts | Done | `runner.py:315-360` |
| Daily runner under a database lock, one runs | Done (advisory lock and running row); see M2 for lock loss | `runner.py:127-182` |
| Write the attempt, then charge with the derived label | Done | `runner.py:403-418` |
| Re-check at charge time | Done, in the transaction that writes the attempt; a small window remains between commit and call (accepted, tested) | `charging.py:132-159` |
| Retries per PLAN 4.2 | Done for codes and days. **Done wrongly** for age (M1) and for late failures via P07 (M3) | `charging.py:300-325` |
| `unknown` handling and resolver | Done; B1, L1, L2 | `resolver.py` |
| Daily ceiling | Done per `run_date`; bypassable (H1) | `runner.py:295-297` |
| Pause, resume, change, cancel | Done (`change` beyond the contract) | `schedules.py` |
| Blocked payment methods | Done on P06's own path; partly on the P07 path (M3) | `charging.py:348-381` |
| Three simulated years, each cadence, every gift once | Done | `test_scheduler_three_years.py` |
| Crash suite: before the attempt row, after it, during the call, after the call before recording | Done. The kill points are real: `CRASH_BEFORE_SEND` comes after the first transaction commits; `CRASH_DURING_CALL` comes after the stand-in records the payment; the `finish_attempt` and `move_gift` crashes are inside the third transaction. `SimulatedCrash` is a `BaseException`, the run row stays `running` (asserted), and restart reads only the database: `Scheduler` holds only deps, `_Run` and the resolver's provider cache live for one call, and only the processor stand-in (standing in for Stripe) keeps key memory. L7 is a naming slip. | `tests/crash/scheduler/test_scheduler_crash.py` |
| Two runners give one charge | Done (threaded test, advisory lock and running row) | `test_scheduler_concurrency.py` |
| Processor down, slow, answering after we gave up | Done | failures, resolver and chaos tests |
| Several schedules in every loop | Partly (L8) | |
| 100% coverage | Done: 874 statements, 184 branches, 100% (re-run) | |

## Removal experiments (mine; one textual change each; scheduler unit, integration and crash tests)

| # | Protection removed | Result |
|---|---|---|
| M1 | resolver `_plan`: attempt still `unknown` check | killed (`test_an_attempt_settled_meanwhile_is_left_alone`) |
| M2 | lookup: `payment.reference == gift` | **SURVIVED** |
| M3 | lookup: `payment.attempt_reference == attempt` | **SURVIVED** |
| M4 | `LOOKUP_SLACK` 1 min → −6 h | **SURVIVED** (harness ignores `created_after`; see B1) |
| M5 | orphan query: `kind = 'saved_charge'` filter | **SURVIVED** |
| M6 | `waiting_gifts`: "no open attempt" clause | **SURVIVED** (the ledger's one-open-attempt rule is a second layer) |
| M7 | `check_wanted`: fee-cover comparison | **SURVIVED** (`cancel_waiting` on change is a second layer) |
| M8 | `check_wanted`: no-customer check | killed |
| M9 | blocking failure: clear `next_attempt_on` | **SURVIVED** (equivalent in practice: `cancel_waiting` cancels it) |
| M10 | needs-person officer email only once | killed |
| M11 | resolver `not_sent`: `MAX_NOT_SENT_RETRIES` bound | **SURVIVED** (the run's own bound at `runner.py:386` is a second layer) |
| M12 | `block_schedules`: cancel waiting gifts | **SURVIVED** (the M9 re-check cancels at charge time) |
| M13 | ceiling: sum over all runs of the day | killed |
| M14 | retry refused → try tomorrow | killed |
| M15 | cancel: cancel waiting gifts | killed |
| M16 | resolver `_apply`: still-`unknown` check | killed |
| M17 | waiting gift: `MAX_DAYS_LATE` | killed |

M2 to M5 have no second layer, so these are real test gaps. M6, M7, M9, M11 and M12 are guarded by another layer, so each layer alone is untested.

Also: the whole scheduler integration and crash suite (139 tests) was re-run with the harness's `FakeLedger` replaced
by the **real P03 `Ledger`** (crash hooks kept). Every test passed, so P06's calls match P03's reason rules and status machines.

## For the integrator

P06 needs:
- **I1:** pass `run_date` = the church's today only, until H1 is fixed. Never loop over missed days.
- **I1:** run `run_day` (or an orphan sweep) for every church that has `started` saved-charge attempts,
  suspended churches included (L2). Run `resolve_unknown` about every 10 minutes.
- **I1:** keep server clocks NTP-synced until B1 is fixed.
- **I1:** no transaction-pooling proxy. Pool size: two connections per church run at once.
- **I1:** audit schedule changes (P06 may not call `audit`).
- **I1/P05:** apply `Limits` to `ScheduleChange` and `NewSchedule` amounts. Work out `fee_cover_cents` and
  `fee_rate` with `fee_rate_for`; P06 trusts them.
- **P07:** call `Scheduler.record_failure` for late failures of saved charges, and `block_schedules_using` plus
  `payment_method_blocked` for blocking codes (M3). Stop computing retries from `attempt_no`.
- **P04:** `ProviderError` from `charge_saved` only when the request certainly was not received (the table in
  `stripe_provider.py:10-23` matches). Customer-scoped lookup (consistent). Return the amount in `ChargeResult` (L6).
- **P05:** start dates on the rule (L3). `first_gift_taken` exactly when a first gift exists.
- **Phase 0 / Fable:** add `change_schedule` and `record_failure` to `SchedulerApi`.

Others need from P06: `SchedulerApi` (P05: create, activate, cancel); `record_failure` and `block_schedules_using`
(P07); `run_day` and `resolve_unknown` (I1).

## What held up

- Write-then-ask: gift, schedule advance and attempt commit together; the key comes from the attempt row; a replay
  rebuilds the identical request with the same key; there is no replay when the gift is not wanted or after the
  window (the contract caps the window at 23 h).
- One gift per (schedule, date): checked in code and refused by the database. The schedule row is locked in every
  writing transaction, so pause, cancel, change and the run take turns. A wrong amount after a change is caught for
  retries, waiting gifts and replays (`TERMS_CHANGED`).
- Only P06 creates `saved_charge` attempts (grep across `src`). Marking an orphan `unknown` never creates a new key,
  so even where M2's assumption fails, no double charge results.
- A webhook settling the attempt first is harmless: the real ledger treats a repeat of the same outcome as a no-op,
  and other moves become `Conflict`, which the run counts and moves past.
- The calendar is dates only. The three-year test uses an independent oracle and covers a DST-skipped day and a
  DST-repeated day.
- Coverage is 100% as claimed. No logging; every SQL statement takes parameters; every church-table query runs in
  `tenant_tx`; email params and run error codes are ids and codes only.
- Hand-back claims checked and true: coverage, kill points, the lock and running-row behaviour, P03 compatibility.
  Claims that are false: section 5 on P07 (M3), and "late by at most 3 days" (H1, M1).
