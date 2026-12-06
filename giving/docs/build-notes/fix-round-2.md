# Fix round 2 (hand-back)

Builder: the fix-round builder, 2026-12-06, directly on the integration branch
`claude/inspiring-gates-79ar6p` (no worktree, not pushed, no pull request). Starting point
`036a318`: the text merge of the remaining screens (`screens.md`), the follow-ups
(`followups.md`, migration 0006) and the end-to-end tester (`i2-e2e.md`). No real Stripe
account was touched and no email was sent. Own PostgreSQL on port 5591 (`/tmp/fixround-pg`)
for day-to-day runs; the final check ran on a fresh throwaway cluster (section 6). Removal
proofs ran in a scratch copy under `/tmp/fixround-scratch/` (never in the repository).
Migration **0007** (`0007_fix_round_2.sql`) is mine: four additive sections (C1 to C4).

## 1. What broke on combination (A)

The first full run of the merged tree (5,267 tests) failed nine, all where the tester's tables
did not yet describe the screens builder's routes, by design:

* `tests/separation/test_cross_church_routes.py::test_every_route_is_described`: eight new
  routes (`settings/proposals/{seq}/{what}`, `settle`, `settle/{attempt}`, the giver's and the
  steward's statement resends, `alerts`, `export` GET and POST);
* every case of `tests/separation/test_blindness_walk.py`: `classify_posts` met unknown POSTs.

Each route is now described for real, never allowed blanket: church A gets a pending policy
proposal and its attempt id (`tests/separation/support.py`); church B's officer, steward and
giver try every new route at A's address, with B's cookie forced onto it, and at B's own
address with A's ids (a proposal number that exists nowhere is `999999999`, since proposal
numbers are per church), with A's tables fingerprinted unchanged. The blindness walk
classifies the new POSTs (export is a read; the rest change something) and, new, **downloads
the church export** as officer, bookkeeper and leader (the walk's church allows it, as two
officers would) and opens the zip, so every CSV is searched for sentinels too
(`blindness._body`); `walked_enough` checks each walker really got the download.

Nothing else failed on combination. Later, the first fresh-cluster check of my own work failed
one settle test and four coverage lines (fixed in `58f7f08`; section 5 lists the gaps it closed).

## 2. Each item

### B. The tester's defects

| Id | Outcome | Where it is guarded now |
|---|---|---|
| D1, D2, D3 | **Already closed by the follow-ups' deposits rule**: the tester's own demonstrations pass on the merged code unchanged; moved into collected tests. C1 makes D1's family stronger still (totals windows are whole deposits). | `tests/separation/test_blindness_walk.py::test_i2_d1_*` (both funds), `test_i2_d2_*` (also checks the flag is shown), `test_i2_d3_*` |
| D4 (HIGH) | **Fixed.** `python -m giving serve` (`giving.web.serve`) runs uvicorn with `access_log=False` and our logging configuration (`uvicorn.access`: no handler, no propagation, off; our own request line names only the route pattern). Whatever else starts the app, its start-up (`create_app`'s lifespan) silences `uvicorn.access` before the first connection and **refuses to start** (`ConfigError`) if any access logger would still write. `run.md`, `install.md`, `setup.md` use `serve`; `run.md` says why and warns about the proxy's own access log. | `tests/web/test_serve.py` (a real uvicorn server on a socket, both via `serve`'s config and as a bare uvicorn with its own default logging and access log on: the program's line is there, the token and `cs_` reference are not; the start-up check; the documents), `tests/ops/test_cli_serve.py` |
| D5 | **Fixed.** Only a 200 to GET/HEAD of `/static/site.css` is cacheable; every other answer, error pages included, is `no-store`. | `tests/separation/test_edges.py` (exception removed; the moved demonstration), `tests/web/test_web_units.py::test_only_the_stylesheets_own_answer_may_be_kept` (the outer layer, by method, path and status) |
| D6 | **Fixed** by refusing, not normalising: the step-up `next` must be the church's home followed by plain segments `[A-Za-z0-9_-]+`; no dot, percent sign, backslash or empty segment, so `..` in any spelling (`%2e`, `%2E%2E%2F`, `.%2e`, `%5c`, double-encoded) and `./` go to the church's home. | `test_edges.py` (`NEXT_VALUES` gains seven `..` spellings; the moved demonstration; a plain page still comes back) |
| D7 | **Fixed centrally**: `checked_form` (every POST form) refuses, with the plain 400 page, any field holding a Unicode control character other than tab, line feed and carriage return (NUL among them), or longer than 2,000 characters (the longest a route takes is a 2,000-character note). | `test_odd_input.py` (defect exceptions removed; NUL, BEL, over-long), `test_web_units.py` (`usable_text`) |
| D8 | **Fixed** in `reconcile`: a month outside 2000..2200 is `InvalidInput` before any arithmetic. | `test_reconcile_signoff.py`, `test_odd_input.py` |
| Flaky test | **Fixed properly.** The test read `pool_size - pool_available`, which counts a returned connection as in use until psycopg's pool worker thread takes it back. `tests/fixtures/pool.py::CheckedOut` counts at `getconn`/`putconn` on the program's own thread: exact, no waiting, and a connection still held is never missed. The assertion is stronger than before (none checked out while the processor is asked, and all given back). The settle screen's test uses it too; the tester's two-second settle in `tests/e2e/conftest.py` is removed. | `test_checkout_flows.py`, `test_screens_settle.py`; removal proof below |

**Tokens in the address (D4, asked to consider).** I kept the link token in the path. Opening
the emailed link already only shows a button; the token is used by the form that button
posts. Taking it out of the address entirely needs either a fragment (read by a script, which
the content policy forbids) or a typed code (a change of the sign-in design). With the access
log impossible to turn on, `Referrer-Policy: no-referrer` and `Cache-Control: no-store` on
every page, the address leaves the browser only to us. The processor's `session_id` on the
return address is Stripe's and cannot move. **For the lead** if a typed code is wanted.

### C1. Totals snapshots align with deposits

Built as decided. **A totals snapshot counts only money paid out in a pulled deposit** that is
`paid` and whose books agree (`matched`), read by the new `LedgerApi.paid_breakdown` (each
gift by its own `charge` line, each correction by its own line, dated as before by when it was
recorded). **Its window is the whole deposits not counted before** for that year
(`totals_payouts`, migration 0007: payout, year, the snapshot that counted it; append-only,
row-level security enabled and forced, select and insert only). So no deposit straddles two
windows, and money not yet paid out, or paid out in a deposit the books cannot yet explain, is
in no total. A snapshot is published only when the cadence allows (`ChurchPolicy.
totals_cadence`: `monthly` by default, at most one snapshot of a year per calendar month in
the church's zone; `per_deposit`, whenever the job runs) **and** the new deposits hold at
least the threshold of distinct givers; otherwise nothing is published and they roll into
the next window. The small-group rule, the change-tree rule and sticky hiding are unchanged
(`plan_snapshot` is untouched). Moving to `per_deposit` is a sensitive change
(`PolicyChange.cadence_quickened`): one officer only proposes it. The cadence is written to the
stored policy only when not the default, so a policy with the default is byte for byte what
the program before 0007 wrote and reads. The totals job publishes this year and the year before
(December's last deposits arrive in January). The deposits planner places each entry in the
window that counted its deposit (`read_entries`), so its "settled window" condition now always
holds (kept). Totals screen and the settings screen say what the figures count (DRAFT).
`docs/giving/PLAN.md` part 5.3 has a short dated note.

**The oracle, extended** (`tests/property/authz/test_authz_deposits_oracle.py`). Its job model
now publishes as built: per run, the arrived deposits whose books agree and not counted
before, a cadence (`World.every`: every run, or every second run standing for monthly), the
threshold, rolling. What it proves:

1. **every world**: nothing an officer sees isolates a group of fewer than *k* givers beyond
   what the published totals and the bank amounts together isolate (the deposits screen adds
   nothing), with known structure and fund-blind; and every deposit's money lies in one
   window, nothing unpaid or unexplained is in a total (a Hypothesis test of its own);
2. **every world in which no deposit holds money of two months**: nothing is isolated beyond
   what the totals alone or the bank amounts alone isolate, fund-blind. Before this round
   property 2 also needed every gift paid out and each deposit in one window: those two now
   always hold. Soaked outside the suite: 3,000 random worlds, no failure
   (`/tmp/claude-0/s/782697927357/scratchpad/c1/soak3.py`, `soak4.out`).

The suite runs 1,500 derandomized worlds plus the enumerated family and new worked examples
(`UNPAID`, `ROLLED`, `MONTHS`, `KNOWN`). The oracle is shown to bite on the old design: with
the follow-ups' windows by recorded time, the year less the bank amount isolated an unpaid
gift (`test_unpaid_money_and_small_deposits_wait`).

**What remains inferable (exactly; each a worked example the oracle catches):**

1. **A deposit's bank amount**, on the screen and the bank statement: a one-gift deposit's
   amount is that gift less the published fee. Inherent.
2. **A deposit that holds the end of one month and the start of the next** (`MONTHS`): the
   window's month cells are cut by the gifts' months, the bank amounts by deposit, so a
   month's total less one such deposit's bank amount can leave one giver's part of the other
   month less another giver's part. Two givers, by totals and bank amounts together (not by
   the deposits screen). Closing it needs the totals to count a deposit's money in one month
   (for example the month it reached the bank). **For the lead.**
3. **Known structure** (`KNOWN`): a viewer who knows a one-gift deposit went to fund X takes
   its bank amount from fund X's total: the rest of fund X's givers in that window. Fund-blind
   it gives nothing. Inherent in showing both per-fund totals and bank amounts.
4. **A second payment once its deposit agrees**: a deposit holding money that is no gift (two
   tabs) is counted in no total while its books disagree; once an officer explains the line
   and it is `matched`, its gifts are counted and the bank amount less them is the second
   payment (less the fee, which the real figures do not show). Stated by
   `test_what_remains_a_second_payment_once_its_deposit_agrees`.
5. **Inequalities, timing and outside knowledge** are outside the proof, as before
   (amounts are never negative; when a snapshot appears tells that a deposit came).
6. **Usability cost:** totals now lag the bank by up to a month (or a deposit), and a
   deposit the books cannot explain keeps its gifts out of the totals until it is explained.

### C2. Late money on a closed gift

A charge closed **"outcome never confirmed"** (attempt `not_sent`, gift `failed`, no retry;
decision 2) whose payment later shows taken is now **recorded as that gift** (R4), on the
processor's own date, through its own attempt: migration 0007 allows `not_sent -> succeeded`,
naming the payment, and **only while the gift is `failed`** (database and ledger);
`finish_attempt` alone never makes the move (`expect=not_sent`, only `move_gift` passes it).
Paths: a payment event, the catch-up and the held-payments job (all `EventApplier`), and the
settle screen, which now lists such charges for 120 days (`LedgerApi.
never_confirmed_attempts`, `ItemKind.NEVER_CONFIRMED`; "Ask the processor now" reads only).
The giver gets a receipt; the officers a new alert, `LATE_MONEY_RECORDED` (DRAFT words). The
money appears in the deposit like any gift (the payout reconciles `matched`).
**It never causes a charge**: nothing here charges; the gift for that due date exists, so the
scheduler makes no other gift or attempt for it (tested: one attempt, one charge per date,
the next month charged normally). A payment through a `not_sent` attempt of a gift that is
**not** failed (the runner's "never sent" with its own retry pending) is recorded as an
**unmatched payment** with an alert, never refused (R4) and never taken as the gift; a gift
paid meanwhile by another attempt makes the late money an unmatched payment as before.

### C3. Rate limiter

Each bucket records `keep_until` (migration 0007): two of **its own limit's** windows after
its window started; `purge` deletes buckets past it (buckets written before 0007 go by the old
"two of the scope's longest windows"). The giver's statement resend is now **three a day per
giver**, both paths (`STATEMENT_RESEND_PER_GIVER`, a day window). The two purge tests were
rewritten to the new rule (a one-minute webhook bucket goes after two minutes, an hourly one
after two hours, the daily one after two days); this is the decision's change of behaviour,
not a weakened test.

### C4. Policy proposals in their own table

`policy_proposals` (migration 0007): the proposal's number is the seq of its `policy.proposed`
entry; row-level security enabled and forced with the tenant policy; the program's login may
only select. `policy_propose` and `policy_decide` (security definer, like `role_grant`) write
the row and its `policy.*` entry in one statement (audit entries as before). The table
refuses an approval by the proposer (a check constraint, even for its owner); `policy_decide`
refuses it too and refuses unless the proposer and the approver are **both active officers
now** (`is_active_officer`). The program checks the same first: a proposer no longer an
officer makes the proposal "no longer approvable" (plain words); an approver who is not is
refused. One pending at a time (a partial unique index); a lapsed one is marked `lapsed` when
the next is made. This supersedes screens note decision 1 and closes its section 7 items 4, 5.

### C5. Export

Every holder now also gets `deposit_funds.csv` (fund rows, fees, corrections exactly as the
deposit screen shows them, **only for deposits whose split the hiding rule shows**:
`Deposits.export_rows`, under the export's own decision) and `signoffs.csv` (month, who,
when; not the recorded totals). The steward also gets `schedules.csv` (terms and the random
giver id; no payment method) and `adjustments.csv` (each refund, return, dispute).
Schedules and corrections are one giver's giving, so they follow `gifts.csv` (steward only).

### C6. Change a repeating gift's date: **not done** (section 7)

### C7. Smaller items

* The **fund-archive race**: the losing request now gets plain words on both sides. The
  scheduler's writes that can make a schedule live run in a savepoint that turns the
  0006 trigger's refusal into `Conflict` ("that fund was closed"; any other refusal is
  still raised); the ledger's archive write runs in its savepoint helper; the archive page
  shows its own words for the loser (it showed the error page: found by the new test).
* **`providers/fake.py`**: a set-up page's readiness is the set-up's own status (recorded at
  completion), a payment page's is its payment's, never the method's flag, as
  `stripe_shapes.checkout_result` maps a session.
* **Checkout's unit tests' hand-made fakes: not done** (section 7).

### C8. Documents

`CHANGELOG.md` has entries for the three notes and this round. `docs/dev/package-contracts.md`
lists the new contract methods and functions.

## 3. Migration 0007

1. `totals_payouts` (C1). 2. `attempt_transition_allowed` and `gift_attempts_guard` with
`not_sent -> succeeded` (C2). 3. `rate_buckets(_global).keep_until` (C3). 4.
`policy_proposals`, `is_active_officer`, `policy_propose`, `policy_decide` (C4). All additive;
the old program keeps working beside it (a stored policy keeps its old shape unless the cadence
is changed).

## 4. Contract changes (all additive)

`ChurchPolicy.totals_cadence`, `TotalsCadence`; `PolicyChange.cadence_quickened`;
`LedgerApi.paid_breakdown`, `never_confirmed_attempts`; `ATTEMPT_TRANSITIONS` +
`(not_sent, succeeded)`; `AlertCode.LATE_MONEY_RECORDED`; `SchedulerApi.all_schedules`;
`ReconcileApi.signoffs`, `MonthSignoff`; `STATEMENT_RESEND_PER_GIVER` window a day.

## 5. Removal proofs (R7)

Runner `/tmp/fixround-scratch/run.py` on a scratch copy of `giving/`, one textual change at a
time, the named tests with `-x`, the file restored. Results:
`/tmp/fixround-scratch/proofs-run1.txt`, `proofs-run2.txt`.

Run 1 (35 removals): 31 caught, 4 survived. Each survivor was closed:

* *D5, every answer under `/static/` cacheable* and *D5, an error answer of the stylesheet
  cacheable*: each condition alone was covered by the other (the app has no other 200 under
  `/static/` and no failing stylesheet answer). Closed by a test of the outer layer with an
  app behind it that answers anything (run 2: caught).
* *C2 ledger, the gift need not be failed*: the database refuses the same (also proved);
  closed by a test that the ledger itself refuses with `Conflict` (run 2: caught).
* *C2 ledger, another payment through the attempt*: **redundant** with `finish_attempt`'s
  "an attempt's payment never changes", which refuses the same; the condition was
  **deleted** and the docstring says why.

Run 2 (26 removals, the run-1 survivors again plus C2's later additions, C3, C4, C5, C7):
24 caught, 2 survived (C5: the hidden-split filter and the decision check of
`Deposits.export_rows`); both closed by tests (run 3: caught).

| Run | Protection removed | Result |
|---|---|---|
| 1 | D4 serve: uvicorn's access log on | caught |
| 1 | D4 serve: uvicorn's own logging config | caught |
| 1 | D4 start-up: the access log not silenced | caught |
| 1 | D4 start-up: no check of an active access log | caught |
| 1 | D4 check: propagation to a handler higher up ignored | caught |
| 1 | D4 docs: run.md starts uvicorn directly | caught |
| 1 | D5 every answer under /static/ cacheable | SURVIVED |
| 1 | D5 an error answer of the stylesheet cacheable | SURVIVED |
| 1 | D6 next: dots and percent signs allowed | caught |
| 1 | D7 forms: fields not checked | caught |
| 1 | D7 forms: control characters allowed | caught |
| 1 | D7 forms: length not limited | caught |
| 1 | D8 month range not checked | caught |
| 1 | flaky fix: the settle processor asked inside a transaction | caught |
| 1 | C1 totals: deposits not yet paid counted | caught |
| 1 | C1 totals: deposits whose books disagree counted | caught |
| 1 | C1 totals: cadence not applied | caught |
| 1 | C1 totals: monthly in UTC, not the church's zone | caught |
| 1 | C1 totals: monthly cadence treated as per deposit | caught |
| 1 | C1 totals: counted deposits not recorded | caught |
| 1 | C1 totals: too few new givers published anyway | caught |
| 1 | C1 ledger: a line that is not the gift's charge counted | caught |
| 1 | C1 ledger: corrections on the payout left out | caught |
| 1 | C1 deposits: an entry's window not the one that counted its deposit | caught |
| 1 | C1 policy: per deposit made by one officer | caught |
| 1 | C1 jobs: last year's snapshot not published | caught |
| 1 | C2 ledger: late money on a charge never confirmed refused | caught |
| 1 | C2 ledger: the gift need not be failed | SURVIVED |
| 1 | C2 ledger: another payment through the attempt | SURVIVED |
| 1 | C2 ledger: finish_attempt alone moves a not_sent attempt | caught |
| 1 | C2 db: a not_sent attempt succeeds naming no payment | caught |
| 1 | C2 db: the gift need not be failed | caught |
| 1 | C2 webhooks: officers not alerted | caught |
| 1 | C2 settle: charges never confirmed not offered | caught |
| 1 | C2 settle: officers not alerted | caught |
| 2 | D5 every answer under /static/ cacheable (run 2) | caught |
| 2 | D5 an error answer of the stylesheet cacheable (run 2) | caught |
| 2 | C2 ledger: the gift need not be failed (run 2) | caught |
| 2 | C2 webhooks: money through a not_sent attempt of an open gift taken as the gift's | caught |
| 2 | C2 settle: an item settled meanwhile applied under its new kind | caught |
| 2 | C2 settle: a canceled never-confirmed charge written | caught |
| 2 | C2 settle: offered without a time limit | caught |
| 2 | C3 a bucket kept for the scope's longest window | caught |
| 2 | C3 purge ignores keep_until | caught |
| 2 | C3 resend cap an hour again | caught |
| 2 | C4 db: the approver may be the proposer (table) | caught |
| 2 | C4 db: the approver may be the proposer (function) | caught |
| 2 | C4 db: the proposer need not be an active officer | caught |
| 2 | C4 db: the approver need not be an active officer | caught |
| 2 | C4 db: the program may write proposals | caught |
| 2 | C4 db: row security off | caught |
| 2 | C4 app: proposer's officer role not re-checked | caught |
| 2 | C4 app: approver's officer role not re-checked | caught |
| 2 | C4 db: a lapsed proposal blocks the next | caught |
| 2 | C5 export: deposit splits regardless of the hiding rule | SURVIVED |
| 2 | C5 export: splits read with any decision | SURVIVED |
| 2 | C5 export: schedules to every holder | caught |
| 2 | C7 scheduler: the trigger's refusal not turned into words | caught |
| 2 | C7 scheduler: any refusal turned into words | caught |
| 2 | C7 web: the archive's losing side not caught | caught |
| 2 | C7 fake: readiness by the method's flag | caught |
| 3 | C5 export: deposit splits regardless of the hiding rule (run 3) | caught |
| 3 | C5 export: splits read with any decision (run 3) | caught |

Also deleted as redundant: `web.routes.officer.sealed_note`'s own 1..2,000 length check,
which D7's central check (and the route's empty-note check) made unreachable; the
fresh-cluster check showed its line uncovered (`8c27e2c`).

Not proved by removal: the documents (C8), the oracle's own model changes (tests, not
protections; the oracle is shown to bite on the old design instead), and C1's "settled
window" condition in the deposits planner, which now always holds (kept as a check; the
window-wide hiding rule it guards is unit-tested directly).

## 6. Checks

`bash scripts/check.sh` at `8c27e2c` (code identical to this note's commit), on a fresh
throwaway cluster (no `GIVING_TEST_DATABASE_URL`): ruff, ruff format (500 files),
`mypy --strict src` (156 files), bandit and pip-audit (no known vulnerabilities) clean;
**5,350 passed** (5,267 at the start of the round, nine of them failing), line and branch
coverage **100.00%** (16,024 statements, 3,664 branches); `core/` and `db/` 100% on their
own; "All checks passed.", exit 0, 22 min 48 s. No xfail or skip added; no test deleted
(the tester's `defects_found` demonstrations were moved into collected tests and the folder
removed). Tests whose expectations changed by decision, and why: the two rate-limit purge
tests (C3), the totals integration tests (rewritten on the real ledger and real deposits for
C1; they used a stand-in ledger answering by recorded time), the follow-ups' deposit-split
tests (their hand-made snapshots replaced by real publishing; one test of a window "waiting
for money not paid out" became "money not paid out is in no window"), the giver's resend
cap (an hour to a day), two web tests that published totals before any payout.

The oracle file now takes longer (property 2 runs on most worlds, not only aligned ones):
the whole suite grew from about 20 to about 23 minutes on this machine.

## 7. Not done, and why

* **C6, changing a repeating gift's date in Manage My Giving: not built.** The scheduler
  already accepts new dates (`ScheduleChange` with cadence, start and anchors; `_next_from`
  skips dates passed and never charges a date twice), but "never two charges for one period
  when a date moves" needs a decision the code does not hold today: moving a monthly gift from
  the 1st to the 15th on the 5th, after the 1st was charged, makes the 15th of the same month
  the next due date (two charges in one month). A rule is needed: either one charge per
  calendar period of the cadence (month, week, half-month) or no charge until one full period
  after the last; for semimonthly and biweekly the "period" is not obvious. I did not want to
  rush a money path. Suggested: the second rule (safer; a move may skip one period, which the
  confirm page states), with tests moving across a due date both ways for each cadence.
* **C7, moving checkout's unit tests off their hand-made ledger, scheduler and givers fakes:
  not done.** About 280 tests; the behaviour across packages already runs on the real stack
  in `tests/integration/checkout`. Not attempted for time.
* No change to how the deposits screen or the totals behave beyond C1 for the residuals in
  section 2 (C1, points 2 to 4): each needs a lead decision.

## 8. For the lead

1. C1 residual 2 (a deposit across a month end) can be closed by counting a deposit's money
   in the month it reached the bank, which changes what a month's total means. Decide.
2. C1 residual 4: a deposit holding a second payment keeps its gifts out of the totals until
   its books agree; once they do, the second payment is visible by difference (less the fee).
   Options: keep those gifts out until the second payment is refunded, or accept.
3. D4: a typed sign-in code instead of a token in the link, if wanted.
4. C6's period rule (section 7).
5. C3 changed two purge tests' expected timings by decision (the one-minute and hourly
   buckets now go sooner); please confirm that is what "per window" meant.
6. A payment through a `not_sent` attempt of a gift that is not failed (C2) is recorded as
   unmatched; if that gift is then retried by its own rules, the giver could be charged twice
   for that due date (officers are alerted to refund). It needs the processor to have charged
   a request it reported as never received, which `contracts.provider` rules out; flagged.
