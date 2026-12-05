# P06 Scheduler: hand-back note

> **Superseded in part by the fix phase** (`fix-scheduler.md`, 2026-12-06): the run is for
> the church's today only; "not found after the window" is never charged again (decision 2);
> retries expire; `record_failure` is the single owner of late failures; the resolver sweeps
> abandoned attempts for every church. Where this note and `fix-scheduler.md` differ, the
> latter is right.

Builder: one Claude Opus 5.5 session, 2026-12-05, branch `worktree-agent-af6331189f611cdd5`
(not pushed; no pull request). Built against the frozen contracts at `77ed73f`.

The worktree was first created at an old commit with no `giving/` folder. Its branch had no
commits of its own, so it was moved forward to `77ed73f` (the commit that holds the Phase 1
brief) before any work began; nothing was merged or rebased, and nothing outside the
worktree was touched.

## 1. What was built

`src/giving/scheduler/`:

| File | What it is |
|---|---|
| `__init__.py` | The public names: `Scheduler`, `SchedulerDeps`, `ScheduleChange`, `RunReport`, `Outcome`, `ResolveReport`, `next_due_date`. |
| `calendar.py` | `next_due_date` (implements `contracts.scheduler.DueDates`), `due_dates`, `check_anchors`. Dates only; month ends fall on the last day; `start_date` is always the first due date. |
| `repository.py` | Every SQL statement of the package. Writes `schedules` and `scheduler_runs` only; reads `gifts`, `gift_attempts`, `authorizations`. |
| `charging.py` | What the run and the resolver share: `SchedulerDeps`, the M9 re-check (`check_wanted`), the saved-charge request built only from rows (`charge_request`), writing down an answer (`record_answer`), the retry rules (`after_failure`), blocking a method and its schedules, `mark_unknown`, `present`. |
| `schedules.py` | create pending, activate, pause, resume, cancel, block, change (`ScheduleChange`). |
| `runner.py` | `run_day`: one church's daily run under the advisory lock and the running row. |
| `resolver.py` | `resolve_unknown`: replay within the window, wait, look up after it (decision D32). |
| `service.py` | `Scheduler`, implementing `SchedulerApi` (checked by mypy), plus `change_schedule`, `run` and `resolve` (which return reports). |

Tests (all new):

| File | What it proves |
|---|---|
| `tests/unit/scheduler/test_scheduler_calendar.py` | the 29th to 31st, leap February, semimonthly days that land together, the year end, bad anchors. |
| `tests/property/scheduler/test_scheduler_calendar_properties.py` | Hypothesis: the rule equals a day-by-day definition written independently; no date skipped or made twice. |
| `tests/unit/scheduler/test_scheduler_present.py` | a broken guarantee stops instead of guessing. |
| `tests/integration/scheduler/harness.py` | in-test stand-ins for P01, P02, P03, P04 (a scripted processor that keeps each key's first answer and raises `OutcomeUnknown`), P11; `SimulatedCrash`. |
| `tests/integration/scheduler/test_scheduler_run.py` | write then ask with the derived label; same day twice; never before the day; pending and paused never charged; first gift taken at checkout; late by at most 3 days, older dates skipped; the daily ceiling; every off switch; a date already given never given again. |
| `tests/integration/scheduler/test_scheduler_failures.py` | card retries on days 1, 3, 5; bank only for insufficient funds, at most twice; no-retry codes; requires action; every blocking code blocks the method and every schedule on it; M9 cancels a retry no longer wanted; processor unreachable, refusing, gifts never sent; one bad schedule does not stop the rest; an unexpected error. |
| `tests/integration/scheduler/test_scheduler_schedules.py` | set-up validation, activation once, another church's schedule not found, pause and resume skip dates, cancel on the due day and while a bank debit is on its way, block, change of amount, method (card replaced by bank) and dates. |
| `tests/integration/scheduler/test_scheduler_resolver.py` | replay with the same label charges once (timeout after charge, before charge, slow answer); lost again; never replayed when no longer wanted; not found after the window; a person decides after three days; mismatched payments never applied; found statuses applied; attempts settled meanwhile left alone. |
| `tests/integration/scheduler/test_scheduler_concurrency.py` | two runs at once give one charge; the advisory lock; the running row without the lock; two runs inserting their row at the same moment; two churches at once; a cancel while a charge is in flight. |
| `tests/integration/scheduler/test_scheduler_three_years.py` | three simulated years of 11 schedules (every cadence, 29/30/31, leap 2028, both clock changes, New Year's Eve), every due gift exactly once. |
| `tests/crash/scheduler/test_scheduler_crash.py` | killed at 7 steps x 3 restart times, in a retry, in the resolver, before closing the run, twice in a row: once each, none lost. |
| `tests/crash/scheduler/test_scheduler_chaos.py` | 150 simulated days x 3 seeds of every processor failure plus crashes: nothing doubled, nothing lost, every due date has its one gift. |

## 2. How it works, in short

**A gift is charged in three steps.** (1) One transaction: `require_giving_enabled(recurring=True)`,
lock the schedule row, the M9 re-check (schedule active, method active, authorization not
revoked, giver active and with a processor customer, and for a retry the gift still matches
the schedule's terms and the active account), the daily ceiling, the gift (`create_gift`), the
schedule's next due date, the attempt (`start_attempt`) and the run's counters, committed
together. (2) `charge_saved` with the attempt's own idempotency key, outside any transaction.
(3) One transaction writing the answer. A run killed between (1) and (3) leaves a `started`
saved-charge attempt; the next run, holding the lock, marks every such attempt `unknown`
(it cannot know whether the request left) and the resolver finds out.

**Order in a run:** gifts waiting after a charge proved never sent; retries due; schedules due.

**Missed dates.** A due date is charged on its day, or at most `MAX_DAYS_LATE` (3) days late
when no run happened on its day (the server was down, or the clocks went forward past the
run's hour). Older dates are skipped. Dates that pass while a schedule is paused or blocked,
while an off switch is on (the run advances them), or after the ceiling (recorded as
cancelled gifts) are never charged later.

**Stops.** Off switch: `stopped_switch`, today's due dates skipped. Ceiling: the gift that
would pass it and every later due gift of the run are created and cancelled
(`over_daily_ceiling`), one officer alert, `stopped_ceiling`; retries not yet reached stay due.
Processor unreachable: the run stops as `failed` / `provider_unavailable`; what is left waits.
An error of ours (`GivingError`) in one item is counted and the run goes on (`failed` /
`item_failed` at the end). Any other exception closes the run as `failed`
(`error.<type>`) and is raised.

## 3. What was not built, and why

- No audit entries for schedule changes: P06 may not call `audit` (package contracts); the
  route or command that makes a change on someone's behalf records it (I1).
- No command line or job loop: Phase 2 (I1). Section 8 says how to wire it.
- No email to the giver when a charge is proved never sent (`not_sent`): it is not a decline
  and the giver has nothing to do; the gift is tried again the next day.
- No catch-up of skipped dates, by design (`CATCH_UP_MISSED_GIFTS = False`).

## 4. Contract problems

1. **`SchedulerApi` has no way to change a schedule** (amount, method, dates), though BUILD
   P06 and PLAN 6.4 require "change". Added `Scheduler.change_schedule(conn, schedule_id,
   ScheduleChange, at=)` beyond the Protocol. Every change needs a new authorization for this
   schedule and method, recorded first by P05 or I1; the old one is revoked with
   `giver_changed_method` or `giver_changed_gift`. **Request:** add it to the contract.
2. **No way for P07 to apply the retry rules to a failure it learns later** (a bank debit
   that comes back R01 days after `processing`). The retry and block rules run only when P06
   records the failure. Added `Scheduler.record_failure(conn, gift_id, attempt_id,
   failure_code, at=)` beyond the Protocol for P07 to call after it has moved the gift to
   `failed`. **Request:** add it to the contract, or say who owns it.
3. **`LedgerApi.finish_attempt` with an `unknown` outcome** is not described. P06 calls
   `finish_attempt(AttemptOutcome(UNKNOWN))` from `started` (the attempt stays open,
   `finished_at` null) and then `record_unknown_check(next_check_at=now+10 min,
   needs_person=False)` to set the first check, which also counts it as check 1. P03 must
   accept both.
4. **`LedgerApi` has no `get_attempt`.** The resolver reads and locks the attempt's status
   in `gift_attempts` directly (reading is allowed) before writing any answer.
5. **`ChargeResult` carries no payment time, card brand or funding**, yet the gift's brand and
   funding freeze when it succeeds (and P08's rate check reads them). P06 takes them from
   the saved method's record and uses the current time as the payment's created time; a
   lookup's `PaymentState` supplies its own. If the method record says `unknown` funding, that
   is frozen. **Suggestion:** add them to `ChargeResult`, or have P06 call `fetch_payment`.
6. **`move_gift` to the same status returns the gift unchanged**, so a retry that fails again
   leaves no new `gift_events` row (the failure is on its attempt row). Relied upon; fine.
7. **`block_schedules_using` cannot email** (it has no failure code). P06's own failure path
   emails `payment_method_blocked`; any other caller (P07) must queue it.
8. **`run_day` and `resolve_unknown` return `None`.** `Scheduler.run` and `Scheduler.resolve`
   return reports for the command line and tests; the Protocol methods call them.
9. **The daily ceiling's meaning** is "the total the day's runs asked for", summed over the
   day's `scheduler_runs.total_cents` (written in the same transaction as each attempt, so a
   crash cannot undercount). Retries count.
10. **`GiftEventReason.SWITCHED_OFF` is not used**: on a switch-off no gift is created; the
    day is skipped by moving the schedules' next date. Retries waiting when a switch is off
    stay due and are tried when it comes back on.

## 5. Assumptions other packages must share

- **Only P06 writes `saved_charge` attempts**, and only while holding the church's scheduler
  lock. The run's crash recovery depends on it: every `started` saved-charge attempt a new run
  finds is treated as a run that died. P05 writes only `checkout` attempts.
- **Only P06 writes `schedules.next_due_date`**, always to a date on the schedule's rule (or
  its start date).
- P05 creates the first gift with `due_date = start_date` and passes `first_gift_taken=True`
  to `activate_schedule`; activation repeated with the same method and authorization is
  harmless. P06 queues `schedule_confirmation` on activation (de-duplicated by P11, so P05
  queueing it too is harmless).
- P07 finishes `processing` attempts and moves their gifts (bank debits); then calls
  `record_failure` for a failure, and `block_schedules_using` plus the email for a method that
  can no longer be used.
- P03's `unknown_attempts_due` returns attempts of every kind; the resolver handles only
  `saved_charge` attempts on scheduled gifts.
- `ProviderFactory.provider_for` raises `SwitchedOff` when the church has no active account,
  and the `BoundProvider` it returns may be used after its transaction ends, for the rest of
  the run. The resolver uses `provider_for_account` (the attempt's own account) for replays
  and lookups, as the contract allows.
- Errors other packages raise on purpose are `GivingError` subclasses. Anything else stops the
  run.
- Emails queued by P06: `gift_receipt` (on success), `gift_failed` (every failure),
  `payment_method_blocked`, `schedule_confirmation`, `schedule_changed`,
  `schedule_cancelled` (only if the schedule was ever set up), `officer_alert`
  (`daily_ceiling_reached` with the church id as subject; `unknown_needs_person` with the
  attempt id, once per attempt).
- Decision D32 rests on Stripe's documented idempotency behaviour: still to verify in
  Stripe's test mode (P04's list).

## 6. The proofs

Each protection below was removed in a scratch copy of `giving/` (one textual change) and the
named tests were run against it: each failed. The script is `proofs.py` in the session
scratchpad.

| # | Protection removed | Guarding test(s) | Failed with |
|---|---|---|---|
| 0 | orphans: a started attempt found later is retried as never sent (new label) | `test_a_run_killed_at_any_step_charges_each_gift_once` | AssertionError: gift <id> charged twice |
| 1 | orphans: a started attempt found later is ignored | `test_a_run_killed_at_any_step_charges_each_gift_once` | AssertionError: UUID('<id>') |
| 2 | OutcomeUnknown treated as never sent | `test_an_unknown_charge_is_replayed_with_its_own_label_and_charges_once` | AssertionError: assert [(datetime.da...), 'created')] == [(datetime.da...), 'unknown')] |
| 3 | resolver replays a gift no longer wanted | `test_a_gift_no_longer_wanted_is_never_replayed_only_looked_up_later` | AssertionError: assert 0 == 1 |
| 4 | resolver applies a found payment that does not match | `test_a_found_payment_that_does_not_match_is_never_applied` | AssertionError: assert 0 == 1 |
| 5 | resolver applies an answer to an attempt settled meanwhile | `test_an_attempt_settled_meanwhile_is_left_alone` | psycopg.errors.RaiseException: attempt status cannot move from failed to succeeded |
| 6 | resolver: a gift whose terms changed is still replayed | `test_a_gift_whose_schedule_changed_is_not_replayed` | AssertionError: assert 0 == 1 |
| 7 | resolver: never-sent gift retried though no longer wanted | `test_a_gift_no_longer_wanted_is_never_replayed_only_looked_up_later` | AssertionError: assert [(datetime.da...1), 'failed')] == [(datetime.da... 'cancelled')] |
| 8 | run: advisory lock ignored | `test_the_advisory_lock_held_elsewhere_stops_a_run` | AssertionError: assert <Outcome.COMPLETED: 'completed'> is <Outcome.BUSY: 'busy'> |
| 9 | run: a young running row ignored | `test_a_running_row_stops_a_run_even_without_the_advisory_lock` | AssertionError: assert <Outcome.COMPLETED: 'completed'> is <Outcome.BUSY: 'busy'> |
| 10 | run: the running-row unique violation not treated as busy | `test_two_runs_writing_their_row_at_the_same_moment_give_one_run` | psycopg.errors.UniqueViolation: duplicate key value violates unique constraint "scheduler_runs_one_running" |
| 11 | run: a day not yet come can be run | `test_nothing_is_charged_before_its_day_or_for_a_day_not_yet_come` | Failed: DID NOT RAISE InvalidInput |
| 12 | run: missed dates caught up (no late limit) | `test_a_missed_day_is_charged_late_once_but_older_dates_are_skipped`, `test_a_gift_never_sent_for_days_is_not_charged_late` | AssertionError: assert [(datetime.da... 'succeeded')] == [(datetime.da... 'succeeded')] |
| 13 | run: the daily ceiling not checked | `test_the_daily_ceiling_stops_the_run_cancels_the_rest_and_alerts_once`, `test_a_retry_that_would_pass_the_ceiling_stays_due` | AssertionError: assert <Outcome.COMPLETED: 'completed'> is <Outcome.STOPPED_CEILING: 'stopped_ceiling'> |
| 14 | run: an off switch does not skip the day | `test_an_off_switch_skips_the_day_and_nothing_is_caught_up` | AssertionError: assert [(datetime.da... 'succeeded')] == [] |
| 15 | run: M9 re-check skipped for a retry | `test_a_retry_is_not_charged_once_the_schedule_is_paused` | AttributeError: 'NotWanted' object has no attribute 'method' |
| 16 | run: a retry on another account is made | `test_a_retry_on_an_account_no_longer_active_is_cancelled` | AssertionError: assert [(datetime.da... 'succeeded')] == [(datetime.da... 'cancelled')] |
| 17 | run: gifts never sent are tried for ever | `test_a_gift_never_sent_too_many_times_is_given_up` | AssertionError: assert ['not_sent', ..., 'succeeded'] == ['not_sent', ...', 'not_sent'] |
| 18 | run: a schedule with an unusable method is not blocked | `test_a_schedule_whose_method_became_unusable_is_blocked_not_charged` | psycopg.errors.RaiseException: an active schedule needs an active payment method and this schedule's unrevoked |
| 19 | run: the gift-for-this-date check removed | `test_a_date_already_given_is_never_given_again` | psycopg.errors.UniqueViolation: duplicate key value violates unique constraint "gifts_one_per_schedule_and_dat |
| 20 | retries: any failure retried the next day | `test_a_card_soft_decline_is_tried_on_days_1_3_and_5_then_no_more`, `test_a_failure_that_allows_no_retry_ends_the_gift` | AssertionError: assert datetime.date(2026, 12, 3) == datetime.date(2026, 12, 5) |
| 21 | retries: a stop or revoke does not block the method | `test_a_stop_or_revoke_blocks_the_method_and_every_schedule_on_it` | AssertionError: assert 'active' == 'blocked' |
| 22 | M9: a blocked or removed method still charged | `test_a_schedule_whose_method_became_unusable_is_blocked_not_charged` | psycopg.errors.RaiseException: an active schedule needs an active payment method and this schedule's unrevoked |
| 23 | M9: a revoked authorization still charged | `test_a_schedule_whose_method_became_unusable_is_blocked_not_charged` | psycopg.errors.RaiseException: an active schedule needs an active payment method and this schedule's unrevoked |
| 24 | M9: a disabled giver still charged | `test_a_giver_who_cannot_be_charged_has_the_date_skipped` | AssertionError: assert [(datetime.da... 'succeeded')] == [] |
| 25 | cancel: waiting retries not cancelled | `test_cancel_stops_a_waiting_retry_but_not_a_bank_debit_on_its_way` | AssertionError: assert [(datetime.da...1), 'failed')] == [(datetime.da... 'cancelled')] |
| 26 | cancel: the authorization not revoked | `test_cancel_on_the_due_day_after_the_charge` | AssertionError: assert None == 'schedule_cancelled' |
| 27 | activate: a repeat is refused instead of harmless | `test_activation_happens_once_and_tells_the_giver_once` | giving.core.errors.Conflict: x |
| 28 | activate: the first gift taken at checkout charged again | `test_a_first_gift_taken_at_checkout_is_not_charged_again` | AssertionError: assert datetime.date(2026, 12, 1) == datetime.date(2027, 1, 1) |
| 29 | resume: missed dates caught up | `test_pause_and_resume_skip_the_dates_in_between` | AssertionError: assert datetime.date(2026, 12, 8) == (datetime.date(2026, 12, 1) + datetime.timedelta(days=21) |
| 30 | resume/change: a date already given given again | `test_resuming_on_a_day_already_charged_does_not_charge_it_again` | AssertionError: assert datetime.date(2026, 12, 1) == (datetime.date(2026, 12, 1) + datetime.timedelta(days=7)) |
| 31 | change: another schedule's authorization accepted | `test_changes_that_do_not_fit_are_refused` | psycopg.errors.RaiseException: an active schedule needs an active payment method and this schedule's unrevoked |
| 32 | change: a retry under the old terms kept | `test_a_change_cancels_a_retry_under_the_old_terms` | AssertionError: assert [(datetime.da...1), 'failed')] == [(datetime.da... 'cancelled')] |
| 33 | create: a schedule starting in the past accepted | `test_a_schedule_that_does_not_add_up_is_refused` | Failed: DID NOT RAISE InvalidInput |
| 34 | calendar: days past a month's end not moved to its last day | `test_scheduler_calendar.py`, `test_scheduler_calendar_properties.py` | IndexError: list index out of range |
| 35 | late failure: a gift that is no schedule's is retried | `test_scheduler_late_failure.py` | giving.core.errors.NotFound: no such payment method |
| 36 | CONTROL: a harmless change (must still pass) | `test_a_run_killed_at_any_step_charges_each_gift_once`, `test_scheduler_run.py` | still passes, as it must |
| 37 | calendar: biweekly steps of 7 | `test_scheduler_calendar_properties.py`, `test_scheduler_three_years.py` | AssertionError: assert False |

Removals 5, 18, 22, 23 and 31 were also caught by the database itself (the attempt status
machine, and the rule that an active schedule needs its own unrevoked authorization for an
active method): the program's check and the database's check each guard the same thing.
Removal 19 was caught by `gifts_one_per_schedule_and_date`; the program checks first so the
run carries on instead of failing. One further removal was tried and did **not** fail any
test: merging semimonthly days that land on the same month-end date (a set instead of a
list in `calendar._month_days`). It is not a protection: `next_due_date` only ever returns a
date strictly after the last, so a repeated date cannot be produced either way.

## 7. Check results

`bash scripts/check.sh` (fresh local PostgreSQL 16 cluster, Python 3.13):

```
== ruff check                     All checks passed!
== ruff format --check            164 files already formatted
== mypy --strict src              Success: no issues found in 54 source files
== bandit -q -r src               (no output)
== pip-audit                      No known vulnerabilities found
== pytest --cov --cov-branch      999 passed in 56.70s
                                  TOTAL 2921 statements, 0 missed, 502 branches, 0 partial: 100%
== core/ and db/ alone            TOTAL 351 statements, 0 missed, 84 branches, 0 partial: 100%
All checks passed.
```

The scheduler package alone, from its own tests only (162 tests, about 45 seconds; the
three-year run is about 24 seconds of that): 874 statements, 184 branches, 100% line and
branch. No `# pragma: no cover`, no `noqa` and no `assert` in `src/giving/scheduler`; no new
dependency.

## 8. For the integrator

```python
from giving.scheduler import Scheduler, SchedulerDeps

scheduler = Scheduler(
    SchedulerDeps(
        pool=pool,
        clock=clock,
        vault=vault,
        tenancy=tenancy,
        ledger=ledger,
        givers=givers,
        providers=provider_factory,
        enqueue_email=notify.enqueue_email,
    )
)
```

- **Daily job:** for each church in `TenancyApi.active_tenants` (a `service_tx`), work out
  its "today" with `local_date(clock.now(), settings.time_zone)` and call
  `scheduler.run_day(tenant_id, run_date=today)`. A `run_date` later than the church's today
  is refused. Run it early in the morning, church time, and again later the same day if a run
  ended `failed` (a second run the same day is harmless). A run that finds another holding the
  church returns `busy`.
- **Resolver job:** `scheduler.resolve_unknown(tenant_id)` every 10 minutes or so for each
  active church. It needs no date.
- **Pool:** a run holds one connection for its lock and uses one more at a time; size the
  pool for that per concurrent church. The lock is a session-level advisory lock: put no
  transaction-pooling proxy (pgbouncer in transaction mode) between the program and the
  database. The `scheduler_runs` row stops a second run if the lock is ever lost; a row left
  `running` by a dead run is closed as `failed` / `abandoned` by the first run an hour later
  (`STALE_RUN_AFTER`).
- The run releases its advisory lock itself when it ends. Do not rely on the pool's reset for
  that: a lock taken on a pooled connection was still held when the next caller asked
  (observed in the tests).
- Constants a church may want to set later: `MAX_DAYS_LATE` (3), `STALE_RUN_AFTER` (1 hour),
  the resolver's check intervals (10 minutes first, then 30; daily once a person is asked),
  `MAX_NOT_SENT_RETRIES` (2). The retry day counts are Phase 0's, in `contracts.scheduler`.
