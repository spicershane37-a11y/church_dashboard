# Fix round 3 (hand-back)

Builder: the fix-round-3 builder, 2026-12-06, on its own worktree branch, started from the
integration head `0cf711b` (fix round 2's hand-back). Not pushed, merged or opened as a pull
request. No real Stripe account was touched and no email was sent. Own PostgreSQL on port
5601 (`/tmp/fix3-pg`) for day-to-day runs; removal proofs in a scratch copy under
`/tmp/fix3-scratch/` (never in the repository). Migration **0008** (`0008_fix_round_3.sql`)
is mine.

Work list: the lead's decisions after fix round 2 (items 1 to 6 below), in that order.

## 1. Late money on a gift that is not failed (money path)

**Built as decided.** Whenever a payment that carries one of our own references is found
taken but cannot be recorded as its gift (it came through an attempt we hold as `not_sent`
while the gift is still open, another attempt of the gift is open, the amount or the kind
differs, ...), it is:

* **recorded** as an unmatched payment naming the gift (`claimed_gift_id`; R4, as before);
* **blocked**: migration 0008's `gift_attempts_guard` refuses any new attempt for a gift
  that an unmatched payment names, **and for any gift of the same schedule and due date**
  (today `gifts_one_per_schedule_and_date` makes that second case impossible; it is tested
  by lifting that constraint inside a rolled-back transaction, so the block does not rest on
  it). The check comes after the guard's gift-status check, so a paid or cancelled gift is
  still refused with the old words. `LedgerApi.money_held` reads the same rule;
* **set aside for a person** at once (new stuck kind `money_held`, subject the gift id;
  the daily self-check counts it until it is resolved) and **the officers alerted**
  (new `AlertCode.MONEY_HELD`, DRAFT words), when the gift could still have been tried
  (not `succeeded` or `cancelled`: a paid gift's second payment keeps only the existing
  unmatched-payment alert). Both the webhooks applier and checkout's completion do this.

So nothing tries again: the daily run skips such a gift (a waiting "never sent" gift and a
failed gift waiting for its retry; its retry does not expire into a "skipped" notice either:
the giver paid), and the resolver never **replays** an open attempt of such a gift (only
looks it up after the window). A payment that names only our attempt (no gift reference) is
now traced to its gift through the attempt (`_gift_of_attempt`; never another account's).
The schedule's next due date is charged as usual.

The block **never lifts**, also after the steward records the payment as refunded (item 4):
a refund does not make a second charge for that date safe. A gift held this way stays in
its status (for example `created`) for good; that is the "missed gift" side of R3.

The ledger's own pre-check in `start_attempt` was written and then **deleted as redundant**:
the database refuses the same attempt and the refusal already reaches the caller as
`Conflict` (`refusals`); the docstring says so.

Proof: `tests/e2e/test_late_money.py::test_money_through_a_charge_held_as_never_sent_stops_that_date`
(a charge refused as never received lands after all, under the same key; 40 days of every
hourly job: one payment for that date, never retried, the run never fails over it, the next
month charged), `tests/integration/scheduler/test_scheduler_money_held.py`,
`tests/integration/webhooks/test_webhooks_payments.py` (`..._stops_the_gift`, the database
and ledger refusals, the attempt-only reference, other accounts, a paid gift not held), the
checkout unit tests (`assert_unmatched` now checks the hold). Removal proofs in section 6.

## 2. Changing a repeating gift's date in Manage My Giving

**Built.** The change page offers a new day for the gift's own cadence (a weekday for weekly
and every two weeks; a day of the month, 1 to 31, for monthly; a pair 15 days apart for twice
a month). The cadence itself is not changed from the web.

**The rule, exactly as built** (`scheduler.schedules.first_date_after_change`, offered as
`SchedulerApi.next_date_for_change`):

1. *Charged* = the latest due date among the schedule's gifts that are `succeeded`,
   `processing`, `pending` or `unknown`, or have an attempt `started`, `unknown`,
   `processing`, `requires_action` (held) or `succeeded`, or that money was recorded for as
   an unmatched payment (`repository.last_charged_date`). A gift that failed or was
   cancelled with nothing in flight is not a charge.
2. *Earliest* = today; if something was charged, also no earlier than the start of the next
   period after it, **by the old cadence and by the new one, whichever is later**
   (`calendar.next_period_starts`): monthly and twice a month, the 1st of the next calendar
   month; weekly, 7 days after that due date; every two weeks, 14 days after.
3. Never on or before a date that already has a gift of the schedule (one gift per schedule
   and date): earliest is moved past the latest gift's date if needed.
4. The first date is the first day on or after *earliest* that the new days fall on (a day
   past a short month's end falls on its last day, as everywhere else; for weekly and every
   two weeks that first date sets the rhythm).

With nothing charged, that is the first such day from today. The review page shows the exact
date ("With the new day, your next gift will be taken on ... Nothing will be taken before
then."), and the permission's wording names it ("starting ..."). Confirming posts the same
choice: if the date moved since the page was shown (a charge happened meanwhile), the
wording differs and the giver is asked to review again. `change_schedule` itself refuses
(`Conflict`) any start date but the rule's, so no caller can do otherwise. The change goes
through the same steps as an amount change: the new permission shown, recorded as shown, the
old one revoked, waiting gifts under the old terms cancelled, `schedule_changed` emailed,
`schedule.changed` audited. `UNIQUE(schedule_id, due_date)` and the one-open-attempt rule are
untouched.

**Also needed, found by the tests:** a gift still in flight when the days change (a bank debit
on its way, an answer lost) that later fails would have been retried before the date shown,
and a lost answer would have been replayed. `check_wanted` now treats a gift due **before the
schedule's start date** (that is, before the last change of days) as no longer wanted: it is
not retried (cancelled, giver and officers told as for any changed terms) and not replayed
(looked up only). Checkout's change wording also accepts a monthly 29th to 31st (and the
second of a twice-a-month pair) starting on a shorter month's last day (`_anchors_fit`).

Tests: `tests/integration/scheduler/test_scheduler_change_days.py` (1st to 15th on the 5th
after the 1st; 15th to 1st on the 20th; before the first charge; nothing charged; on the due
day before the run; to the 31st from mid-January; off the 31st in February; 16th and 31st
starting 28 February; unknown, processing and held charges; a waiting retry cancelled; a
retry in flight; money held; a gift left `unknown` with nothing open; an unknown charge from before the move never replayed; a bank
debit failing after the move never retried early; weekly later and earlier in the week; every
two weeks; twice a month; a date that already has a gift; a cadence change through the
scheduler, both ways (monthly to weekly, weekly to monthly); a stale date refused, and one later than the rule's too; and a **Hypothesis
property**: any cadence, any sequence of up to six moves at any time, charges that succeed,
decline and retry or lose their answer: no month has two charges (twice a month: three),
weekly charges at least 7 days apart and two-weekly 14, and between one move and the next no
attempt for a date before the date shown). Web: `tests/web/test_manage_pages.py` (the date and
wording shown, carried to confirm, stored; a date moved by a charge is reviewed again; days
not in the list; each cadence's choices). End to end:
`tests/e2e/test_repeating_and_manage.py::test_manage_my_giving_move_the_day_never_charges_twice_in_a_month`
(both directions, 80 days of the real runner). Route tables: `tests/separation/
test_cross_church_routes.py` (review and confirm post a day), `test_odd_input.py` (`day`).
One existing test changed by decision: `test_new_dates_start_from_the_new_start_date`
(weekly charged 1 December, moved to twice a month: 15 December is now refused, the first
date is 15 January).

## 3. Month-end deposits

**Built as decided.** In the blind totals a month's figure is now the money that reached the
bank in **deposits dated in that month** (the payout's arrival date): `LedgerApi.
paid_breakdown` puts every charge and correction line of a payout in its arrival month and
year; a year's snapshots take only payouts dated in that year (`_CANDIDATES`); the deposits
planner places each entry in that same cell (`read_entries`). Nothing is split across months
or years. Applied to: totals snapshots; the officers' month sign-off (already by arrival
date, unchanged); the church export (`totals.csv` columns `deposit_year`, `deposit_quarter`,
`deposit_month`); the totals screen ("Deposited in December 2026", "Deposited in quarter 4 of
2026", "Deposited in 2026", and a sentence saying a gift at a month's end may count in the
next month, and that each giver's statement is still by gift date). **The giver's own
year-end statement is unchanged** (by gift date). PLAN 5.3 has a dated note.

**The oracle** (`tests/property/authz/test_authz_deposits_oracle.py`) models a payout's month
(`World.month_of`: the latest month of its money) and counts every paid entry there.
Property 2 (nothing isolated beyond what totals alone or bank amounts alone isolate,
fund-blind) is now checked for **every** world, not only worlds without a month-end deposit.
The `MONTHS` worked example isolates nothing now in either model
(`test_a_deposit_across_a_month_end_isolates_nothing_now`); the same test shows the old
reading (each gift in its own month) still isolating the two givers, so the oracle bites on
the old design. 1,500 derandomized worlds plus the enumerated family pass. The file now runs
in about 5 minutes on this machine.

Tests changed by decision: the ledger's paid-breakdown test (now each deposit in its own
month) and `test_a_deposit_holding_two_years_is_counted_in_each` (replaced: a deposit across
the year end is counted only in the year it is dated). New: two deposits of one window each in
their own month, entries placed in their deposit's month, the screen's words, the export
header.

**For the lead:** a church that had published snapshots under the old rule would see a
year's month cells shift once this runs (the cumulative figures are recomputed by deposit
month). No church has real data yet, so I did not write a transition; before any real
church, either keep it so or start the year's snapshots afresh.

## 4. A deposit holding a second (duplicate) payment

**Built.** There was no way in the program to explain an unmatched payment at all (the
ledger's `resolve_unmatched_payment` had no caller), so such a deposit stayed unmatched for
good. Now:

* new action `explain_unmatched_payment`: the **steward's only** (default permissions), with a
  reason and a fresh code; also refused to a role a church's policy widened with it (as the
  lines are: `IDENTITY_ACTIONS`). Officers and the bookkeeper see only the existing flag
  ("Something in this deposit is not explained yet"), and are refused, and the refusal
  logged, if they post it;
* the steward's deposit lines page (itself the logged path) offers, for each payment that is
  no gift's, "What happened": refunded in the processor's site, or not a gift;
* `POST .../church/deposits/{payout}/lines/{line}/explain`: `DepositsApi.explain_payment`
  decides and writes the audit entry (payout, line, resolution) in its own committed
  transaction **before** anything changes; then `ReconcileApi.unmatched_line` checks the line
  is this deposit's and an open unmatched payment (and the stored verdict is current), the
  ledger records the decision, the `money_held` item of the gift it named (item 1) is
  resolved, and `ReconcileApi.recheck_payout` works the deposit out again (matched).

**The residual, accepted and documented** (`docs/security-model.md`, the oracle's
`test_what_remains_a_second_payment_once_its_deposit_agrees`): once the steward has explained
the payment and the deposit agrees, its gifts are counted, and the deposit's bank amount less
them is the second payment (less the fee).

Tests: `tests/e2e/test_late_money.py::test_only_the_steward_explains_the_held_money_and_then_the_deposit_agrees`,
`tests/web/test_church_money.py::test_the_steward_explains_a_payment_no_gifts_and_the_deposit_agrees`,
`tests/integration/authz/test_authz_deposits.py::test_only_the_steward_explains_a_payment_with_a_reason_and_it_is_logged_first`,
`tests/integration/reconcile/test_reconcile_unmatched_line.py`; the route is in the
cross-church table and the blindness walk's list of changing posts.

## 5. Sign-in links

Unchanged, as decided. `docs/security-model.md` has a new section "Sign-in links (for the
outside reviewer)": what is built (single use, 15 minutes, a page with a button, the token
used only by the posted form, hashes only), why the token stays in the address, what keeps
the address from spreading (no access log and the start-up refusal, `no-referrer`,
`no-store`), and the residual risk (the person's own mail and history; a proxy or inspecting
network in front of us; what someone with an unused link can do). The rate-limiter purge
timing change of fix round 2 stands as confirmed.

## 6. Checkout's unit tests off their hand-made fakes: **not done**

Not started, for time, after items 1 to 5. Exactly what remains: in `tests/unit/checkout/`,
**159 test functions (235 collected cases)** in `test_checkout_complete.py` (72),
`test_checkout_start.py` (43), `test_checkout_expire.py` (28) and `test_checkout_change.py`
(16) still run on `fakes.World`'s hand-made `FakeLedger`, `FakeScheduler`, `FakeGivers`,
`FakeTenancy`, `FakeReconcile`, `FakeReads` and its own processor stand-in (the outbox and
stuck items there are already the strict ones from `tests/fixtures/strict.py`).
`test_checkout_wording.py` (19 functions, 59 cases) is pure and needs no neighbour. The same
behaviour across packages runs on the real stack in `tests/integration/checkout`.

## 7. Removal proofs (R7)

Runner `/tmp/fix3-scratch/run.py` on a scratch copy of `giving/` (`/tmp/fix3-scratch/copy`),
one textual change at a time, the named tests with `-x`, the file restored. Results:
`/tmp/fix3-scratch/proofs-run1.txt`, `proofs-run2.txt`.

Run 1 (41 removals): 36 caught, 5 survived. Each survivor was closed:

* *the new cadence's period ignored*: no test changed the cadence to one with a longer
  period. Added `test_a_new_monthly_cadence_waits_for_its_own_period` (run 2: caught).
* *only succeeded gifts count as charged* (the gift-status half of the rule): every tested
  case was also covered by the attempt half. Added
  `test_a_gift_left_unknown_with_nothing_open_counts_as_charged` (a stranded `unknown` gift
  whose attempt was closed; run 2: caught).
* *a year's snapshot takes deposits of another year as candidates*: harmless to the figures
  (the breakdown is by year too) but it recorded the other year's deposit as counted. Added
  `test_a_years_snapshot_records_only_the_deposits_dated_in_it` (run 2: caught).
* *no fresh code* and *no reason* for `explain_unmatched_payment`: `decide` requires both
  anyway for an action that shows someone's amount, so the run's test files could not see the
  set membership. Caught in run 2 by the existing rule test
  `test_the_identity_actions_all_need_a_reason_and_a_fresh_code` (added to the run) and a new
  audit-writer test (an entry of this action without its reason is refused).

Also **deleted as redundant** (not run): the ledger's own "money held" pre-check in
`start_attempt` (section 1). After run 1 the migration's money-held check was moved after the
gift-status check (so a paid gift is refused with the old words: found by the full check);
for an open gift, which is what the proofs remove it for, it is the same check.

| Run | Protection removed | Result |
|---|---|---|
| 1 | 1 db: money held does not block a new attempt | caught |
| 1 | 1 db: only the gift itself blocked, not its schedule and due date | caught |
| 1 | 1 run: a waiting or failed gift with money held is charged | caught |
| 1 | 1 run: a held gift's retry expires with a skipped notice | caught |
| 1 | 1 resolver: a held gift's open attempt replayed | caught |
| 1 | 1 webhooks: the gift not held | caught |
| 1 | 1 webhooks: a paid or cancelled gift held too | caught |
| 1 | 1 webhooks: officers not alerted | caught |
| 1 | 1 webhooks: a payment naming only our attempt claims no gift | caught |
| 1 | 1 webhooks: an attempt on another account claims its gift | caught |
| 1 | 1 checkout: the gift not held | caught |
| 1 | 1 checkout: a paid gift held too | caught |
| 1 | 2 rule: monthly, the next day after the charge (no period) | caught |
| 1 | 2 rule: weekly, the next day after the charge (no full period) | caught |
| 1 | 2 rule: the old cadence's period ignored | caught |
| 1 | 2 rule: the new cadence's period ignored | SURVIVED |
| 1 | 2 rule: a date that already has a gift may be the first | caught |
| 1 | 2 rule: never before today dropped | caught |
| 1 | 2 charged: only succeeded gifts count | SURVIVED |
| 1 | 2 charged: open and held attempts do not count | caught |
| 1 | 2 charged: money held does not count | caught |
| 1 | 2 change: any start date accepted | caught |
| 1 | 2 runs: a gift due before the new start retried or replayed | caught |
| 1 | 2 web: a day not in the list accepted | caught |
| 1 | 2 checkout: a month-end day fits any start | caught |
| 1 | 3 ledger: money in the gifts' own months (the old rule) | caught |
| 1 | 3 ledger: deposits of another year counted | caught |
| 1 | 3 totals: deposits of another year are candidates | SURVIVED |
| 1 | 3 deposits: an entry placed in its recorded month | caught |
| 1 | 3 screen: periods not said to be deposits | caught |
| 1 | 3 export: the old column names | caught |
| 1 | 4 authz: a widened officer may explain | caught |
| 1 | 4 authz: not logged first | caught |
| 1 | 4 authz: the steward's default lacks it | caught |
| 1 | 4 authz: no fresh code needed | SURVIVED |
| 1 | 4 authz: no reason needed | SURVIVED |
| 1 | 4 web: the held gift not released | caught |
| 1 | 4 web: the deposit not checked again | caught |
| 1 | 4 reconcile: another deposit's line | caught |
| 1 | 4 reconcile: a stale verdict not refused | caught |
| 1 | 4 reconcile: any line taken as a payment to explain | caught |
| 2 | 2 rule: the new cadence's period ignored (run 2) | caught |
| 2 | 2 charged: only succeeded gifts count (run 2) | caught |
| 2 | 3 totals: deposits of another year are candidates (run 2) | caught |
| 2 | 4 authz: no fresh code needed (run 2) | caught |
| 2 | 4 authz: no reason needed (run 2) | caught |

Not proved by removal: the documents and wording (`security-model.md`, CHANGELOG, PLAN note),
the oracle's own model change (a test, not a protection; shown to bite on the old reading),
and the trigger's schedule-and-due-date branch is proved only with the uniqueness rule lifted
inside the test.

## 8. Checks

`bash scripts/check.sh` at `beadeb5` (code identical to this note's commit), on a fresh
throwaway cluster (no `GIVING_TEST_DATABASE_URL`): ruff, ruff format (503 files),
`mypy --strict src` (156 files), bandit and pip-audit (no known vulnerabilities) clean;
**5,441 passed** (5,350 at the start of the round), line and branch coverage **100.00%**
(16,199 statements, 3,726 branches); `core/` and `db/` 100% on their own; "All checks
passed.", exit 0, 23 min 14 s. No xfail or skip added; no test deleted. The first fresh run
before the last commits found one failure (a paid gift's attempt refused with the new
words instead of the old: fixed by ordering the trigger's checks, section 7) and three
uncovered branches (a gift already held, and a weekly change without a weekday: tests
added).

Tests whose expectations changed by decision, and why: item 1, the webhooks test of money
through a never-sent attempt of an open gift (now also held, refused a new attempt, alerted)
and the after-review test of an old attempt's late success (one more alert), and checkout's
`assert_unmatched` (checks the hold); item 2, `test_new_dates_start_from_the_new_start_date`;
item 3, the ledger's paid-breakdown test, the two-years deposit test (replaced), the export
header and the totals screen's words.

## 9. For the lead

1. **"The same emailed confirm-link step as other changes"**: there is no emailed confirm
   link for changes today. A change is made in a session that itself began with an emailed
   sign-in link, then confirmed on the review page with the permission shown (and a
   `schedule_changed` email after). The date change uses exactly that path. If an emailed
   confirmation link before a change takes effect is wanted, it is a new flow for every
   change: decide.
2. The money block of item 1 is permanent, also after a refund. If officers should be able
   to release a gift for a deliberate re-charge, that needs a decision and a logged action.
3. Item 3's transition for snapshots already published (section 3).
4. A cadence change (monthly to weekly) is not offered on the web; the scheduler's interface
   allows it with the later of both periods.
5. Item 6 not done (section 6).
