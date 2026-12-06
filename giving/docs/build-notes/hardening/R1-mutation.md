# R1 hardening review: mutation testing

Reviewer R1 (mutation testing), on commit `0cf711b` ("docs: the fix-round-2 hand-back note").
A reviewer's note: it reports faults; it changes nothing in `src/`. The only code added is new
tests under `tests/mutation_found/`.

## Result in one paragraph

2,356 mutants were run against `ledger`, `scheduler`, `checkout`, `webhooks`, `reconcile`,
`authz`, `audit`, `vault`, `tenancy` and `core/money.py` + `core/clock.py`, including 78
hand-made SQL mutants over 73 statements. 2,170 were killed by the existing suite (92.1%;
94.3% once the 56 equivalent mutants are set aside). 186 survived both the package's own tests
and every other test in the suite that runs the mutated line. Of those, 56 are equivalent (or
masked by a second check that gives the same result), 28 were real gaps and are now closed by
13 new test modules (each verified to pass on the real code and fail on its mutant), and 102 are
gaps left open (26 of them only a concurrent interleaving could show). **No defect in `src/`
was found**: every surviving mutant I chased ended in a missing test, not wrong code. One
defect in the test suite itself was found (below, LOW).

## Method

**Tool.** mutmut 3.10.0 (in the dev requirements) was not used: it has no `[tool.mutmut]`
config here, it needs one full baseline run of the 25-minute suite with its own trampolines,
and several security tests read the source files, which mutmut rewrites. I wrote a small
runner instead (kept in the session scratch, `/tmp/r1-scratch/`, not committed):

* `mutgen.py` parses each file with `ast` and makes **source-level** mutants: it replaces the
  exact character span of one node, so the rest of the file is byte-identical. Operators:
  arithmetic (`+`↔`-`, `*`↔`//`, `/`→`*`, `%`→`//`), comparison (`<`→`<=`,`>=`; `<=`→`<`,`>`;
  `>`→`>=`,`<=`; `>=`→`>`,`<`; `==`↔`!=`; `in`↔`not in`; `is`↔`is not`), boolean (`and`↔`or`,
  drop `not`), negate every `if` condition, constants (int `n`→`n+1`, `0`→`1`, `1`→`0`,
  `True`↔`False`), return value (`return x`→`return None`), statement deletion (call
  statements, `raise`, `assert`, augmented assignment → `pass`). Docstrings, annotations,
  imports, f-strings, `cast(...)` and `TYPE_CHECKING` blocks are not mutated; string
  constants are not mutated automatically (SQL was mutated by hand, below).
* `runner.py` runs each mutant in one of 4 copies of `giving/` (never the worktree), with
  `PYTHONDONTWRITEBYTECODE=1`, a 3 GB address-space limit per run, `pytest -x` (stop at the
  first failure), and restores the file afterwards. Postgres: a private cluster on port 5611
  (`/tmp/r1-pg`), `trust` auth. At most 4 test processes ran at once.

**Selection (seed `20261206`).** Every mutant on a *rule line* was run: a line holding a
comparison, boolean, `if` condition, `raise` or `assert` **and** a word of the money,
tenancy, authorization or crypto rules (amount, cents, fee, total, status, state, church,
tenant, threshold, window, deadline, expiry, idempotency, signature, hmac, digest, tolerance,
minimum, maximum, role, grant, seal, nonce, verify, small, `_at`, now, before, after, until,
key, limit, refund, dispute, currency, count, attempt). On top of that, a random sample
(`random.Random(20261206)`) of the other mutants: 150 per money-path package (ledger,
scheduler, checkout, webhooks) and 80 per other package (core had only 77 left, all taken).
The full generated set was 5,145 mutants; 2,278 were selected, plus the 78 SQL mutants.

**Stage 1: the package's own tests.** Per-test coverage (`--cov-context=test`) of each
package's unit, integration, property, security (and crash, for the scheduler) tests gave,
for each line, the tests that run it; each mutant ran only those, fastest first, property
tests last. A mutant whose line no test runs (module level: constants, SQL strings) ran the
package's whole group. A collection error caused by the mutant (17 vault mutants that make
a module-level `LocalKeyVault` refuse its key) and a hang (9, timeout) count as killed.

**Stage 2: the rest of the suite.** Per-test coverage of the *whole* suite (5,350 tests, in
4 shards) gave, for each stage-1 survivor, every test outside its package group that runs
the mutated line (for a SQL constant, every line that uses the constant). 226 of the 268
stage-1 survivors had such tests and were run against them; 42 had none. **Limit:** to fit
the time, a mutant with more than 40 such tests ran a round-robin sample of 40 across test
files (71 mutants were capped this way), with a 15-minute timeout (none hit). So "survived"
means: survived its package's tests in full and up to 40 other tests that run the line.

**SQL.** 78 hand mutations over 73 statements in the money and tenancy paths
(`/tmp/r1-scratch/sqlmuts.py`): drop `FOR UPDATE` / `FOR SHARE` (14), drop `ON CONFLICT`
(5), move a comparison on a date, instant or keyset by one (`<`↔`<=`, `>=`→`>`, `=`→`<=`;
21), drop a status / kind / revoked / category / guard filter (33), drop a tenant filter or
`app_tenant_id()` / `app_is_service()` (5). They ran exactly like the others (stages 1, 2).

**Every surviving mutant was then read** and given one verdict: equivalent (E), gap closed
by a new test (G), gap left open (O), gap left open that only a race can show (R), or
defect (D). Where a verdict rests on reasoning I did not check by running code, its note
says "unverified".

## Counts and mutation scores

"killed (pkg tests)" is stage 1, "killed (wider suite)" is stage 2; "survived" is what both
stages let live. *score (all)* = killed / mutants. *score (non-equiv)* = killed / (mutants −
equivalent). *score with new tests* adds the gaps closed by `tests/mutation_found/`. The
"sql" row is the hand-made SQL mutants (all on rule lines), not counted in the package rows.

| package | mutants | rule-line | sampled | killed (pkg tests) | killed (wider suite) | survived | equivalent | gap closed | gap open | defect | score (all) | score (non-equiv) | score with new tests (non-equiv) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| ledger | 338 | 188 | 150 | 321 | 6 | 11 | 4 | 5 | 2 (0 race) | 0 | 96.7% | 97.9% | 99.4% |
| scheduler | 364 | 214 | 150 | 288 | 39 | 37 | 6 | 9 | 22 (9 race) | 0 | 89.8% | 91.3% | 93.9% |
| checkout | 353 | 203 | 150 | 323 | 0 | 30 | 9 | 3 | 18 (6 race) | 0 | 91.5% | 93.9% | 94.8% |
| webhooks | 312 | 162 | 150 | 282 | 6 | 24 | 9 | 1 | 14 (0 race) | 0 | 92.3% | 95.0% | 95.4% |
| reconcile | 235 | 155 | 80 | 225 | 1 | 9 | 0 | 0 | 9 (1 race) | 0 | 96.2% | 96.2% | 96.2% |
| authz | 190 | 110 | 80 | 170 | 9 | 11 | 2 | 0 | 9 (0 race) | 0 | 94.2% | 95.2% | 95.2% |
| audit | 118 | 38 | 80 | 113 | 0 | 5 | 1 | 1 | 3 (0 race) | 0 | 95.8% | 96.6% | 97.4% |
| vault | 125 | 45 | 80 | 112 | 0 | 13 | 7 | 2 | 4 (2 race) | 0 | 89.6% | 94.9% | 96.6% |
| tenancy | 152 | 72 | 80 | 125 | 18 | 9 | 2 | 1 | 6 (3 race) | 0 | 94.1% | 95.3% | 96.0% |
| core | 91 | 14 | 77 | 82 | 1 | 8 | 4 | 4 | 0 (0 race) | 0 | 91.2% | 95.4% | 100.0% |
| sql | 78 | 78 | 0 | 47 | 2 | 29 | 12 | 2 | 15 (5 race) | 0 | 62.8% | 74.2% | 77.3% |
| TOTAL | 2356 | 1279 | 1077 | 2088 | 82 | 186 | 56 | 28 | 102 (26 race) | 0 | 92.1% | 94.3% | 95.6% |

## What the survivors say

* **Boundaries were the commonest gap.** Most closed gaps are an edge nobody tried: the last
  start day (`today + 366 days`; an existing test calls 2027-12-01 "the last day allowed",
  but the rule allows 2027-12-02), the longest e-mail address, a covered fee equal to the
  gift, a 1-cent payment or statement line, a revocation at the very moment of the
  permission, a gift dated 1 January of the next year (the statement query's `< end`
  survived as `<= end`), eight distinct bytes in a master key.
* **Naive times.** `require_aware` / `format_instant` could be deleted from
  `start_attempt`, `finish_attempt`, `revoke_authorization` and the audit writer, and both
  `require_aware` copies could treat a zone with no offset as aware. A naive time would be
  read in the database server's zone. Closed.
* **Officers' alerts were checked only at the end.** The outbox keys an alert by subject and
  day, so "alert on the first failure, not when set aside" looked the same as the real rule
  (resolver and runner). A not-sent retry raising a false `gift_failed_final`, and a
  "policy changed" alert on every settings change, also lived. Closed.
* **Recorded facts nobody read back:** the card funding of a scheduled gift; the date of a
  reversal read from a late event (`_occurred` used our clock). Closed. Still open: the
  `succeeded_at`/funding a person-settled gift records (scheduler/settle.py 1535-1539,
  MEDIUM for 1537), the church phone in a change's authorization wording (2182, MEDIUM).
* **Checks that mask each other.** Many survivors are one of two checks for the same rule:
  the SQL that lists due schedules filters `status = 'active'` and the runner re-checks
  `_is_due` after locking; dropping either alone changes nothing. They are counted
  equivalent (SQL side) or race gaps (re-check side). Only fault injection or a driven
  interleaving can test such a pair; this suite has `two_at_once` for the ledger only.
* **Locks.** 14 `FOR UPDATE` / `FOR SHARE` drops: 5 killed by existing tests, 1 by a new
  race test (authorization revoke vs. attach), 3 masked by a database trigger or a second
  lock, 5 untested (R). Advisory locks in the scheduler, vault and tenancy are in the same
  state (R). Nothing in this review shows that a race is *possible*, only that no test
  would notice one.
* **SQL money paths still open (MEDIUM):** reconcile's month totals counting a payout that
  arrives on the 1st of the next month (100055, 100057) or the payout line itself (100056);
  the same payout status change seen twice (100052, would raise instead of returning
  `False`); deposit lines of payouts already decided (100067).
* **authz planner, unverified (MEDIUM):** three mutants in the small-group planners
  (`authz/deposits.py:284`, `authz/totals.py:226`) survived the oracle and property tests. I
  did not get to prove whether they can change what is shown; they deserve a look by the
  authz owner.

## Defects

No defect in `src/` was found. Every surviving mutant I examined ended in a missing test or
an equivalent mutant, not in wrong behaviour of the real code.

One defect in the **test suite**:

| # | Severity | Owner | Defect |
|---|---|---|---|
| T1 | LOW | I1-ops / I1-web (tests) | `pytest tests/ops` (or `tests/ops/test_cli_serve.py`) on its own **fails at collection**: `test_cli_serve.py` imports `tests.web.test_serve`, which imports `fastapi.testclient` at module level; with starlette 1.10.0 and `httpx` (not `httpx2`) that import warns `StarletteDeprecationWarning`, and `filterwarnings = ["error"]` turns it into an error. The full suite is green only because `tests/web/support.py` imports the test client first under `warnings.catch_warnings()`. Found when stage 2 ran three vault mutants with `test_cli_serve.py` first. Fix: import the test client through `tests/web/support.py` (or suppress the warning in `tests/web/test_serve.py`) so order does not matter. Not fixed here (reviewer). |

Observation (not a defect): the existing test
`test_a_schedule_on_its_rule_within_a_year_and_its_limits_is_accepted` labels 2027-12-01 "a
year ahead, the last day allowed"; the code allows 2027-12-02. The new test covers the real
edge.

## New tests (`tests/mutation_found/`: 13 test modules and `__init__.py`, 30 tests)

Each passes on the real code and fails on the mutant(s) named in its comments; all 28 "G"
mutants were re-verified together against the final files. `ruff check`, `ruff format
--check` and `mypy --strict src` (the check's own scope) pass; `mypy --strict
tests/mutation_found` is also clean. `tests/security` still passes with them in place (licence
lines, fake-looking fixtures, clock discipline, no floats).

| File | Kills |
|---|---|
| `test_core_money_time.py` | 5077, 5125, 5132, 5139 |
| `test_ledger_boundaries.py` | 12, 171, 291, 337, 417, SQL 100011 (also 28, 44, 185, 344, which stage 2 found killed by web/checkout tests: these make the ledger's own tests enough) |
| `test_ledger_locks.py` | SQL 100004 (100003 survives it: masked by the trigger) |
| `test_scheduler_schedule_rules.py` | 1287, 1290, 1294, 1297, 1313 |
| `test_scheduler_set_aside_alerts.py` | 978, 1131 |
| `test_scheduler_retry_not_sent.py` | 1273 |
| `test_scheduler_card_facts.py` | 771 |
| `test_scheduler_change_authorization.py` | SQL 100037 |
| `test_checkout_plan_rules.py` | 1637, 1659, 1682 |
| `test_webhooks_correction_time.py` | 2747 |
| `test_vault_master_key_rule.py` | 4611, 4613 |
| `test_tenancy_policy_alert.py` | 4725 |
| `test_audit_naive_time.py` | 4506 |


## What I could not do

* **Not the full mutant set.** 2,356 of 5,145 generated mutants (+78 SQL) were run: every
  rule-line mutant plus a seeded sample. Scores for the unsampled rest are unknown.
* **Stage 2 was capped** at 40 of the other covering tests for 71 mutants, so a few
  "survivors" might be killed by a test I did not run. Every survivor ran its package's
  tests in full.
* **Race gaps (26) were not closed.** They need a driven interleaving per site; only the
  ledger has a harness (`two_at_once`), and I used it for one lock.
* **Several verdicts rest on reading, not running** (marked "unverified"), notably the
  authz planner survivors.
* **mutmut was not used** (reasons above); the runner is in `/tmp/r1-scratch/` (session
  scratch, not committed): `mutgen.py`, `runner.py`, `sqlmuts.py`, `stage2.py`, `cap.py`,
  `verify.py`, `verdicts.py`, `final.py`, with `results.jsonl` and `stage2results.jsonl`.
* No Stripe account was touched and no email was sent; all runs used the fake processor and
  the test outbox.

## Every surviving mutant

Verdicts: **E** equivalent or masked, **G** gap closed by a new test, **O** gap open
(severity in the note), **R** gap open that only a race can show, **D** defect (none). Ids
are the runner's mutant ids (100000+ are the hand-made SQL mutants).

| id | file:line | mutation | verdict | why / test |
|---|---|---|---|---|
| 12 | ledger/_db.py:53 | `instant.tzinfo is None or instant.utcoffset() is None` → `(instant.tzinfo is None and instant.utcoffset() is None)` | G | tests/mutation_found/test_ledger_boundaries.py (a zone without an offset) |
| 22 | ledger/api.py:92 | `200` → `201` | O | LOW: UNKNOWN_DUE_LIMIT=200 never reached by a test |
| 117 | ledger/api.py:256 | `False` → `True` | E | get_attempt default for_update False->True only adds a row lock; no result differs |
| 168 | ledger/api.py:370 | `raise Conflict("only an attempt whose outcome is unknown is settled by` → `pass` | E | masked: finish_attempt(expect=UNKNOWN) raises the same Conflict |
| 171 | ledger/api.py:395 | `require_aware(at, "at")` → `pass` | G | tests/mutation_found/test_ledger_boundaries.py (naive time to start_attempt) |
| 250 | ledger/api.py:529 | `100` → `101` | O | LOW: default limit 100 of unknown_attempts never reached |
| 258 | ledger/api.py:556 | `amount > 0` → `(amount >= 0)` | E | amount == 0 is refused by the first clause before the sign test |
| 261 | ledger/api.py:556 | `ADJUSTMENT_SIGN[kind] > 0` → `(ADJUSTMENT_SIGN[kind] >= 0)` | E | ADJUSTMENT_SIGN values are +1/-1, never 0 |
| 291 | ledger/api.py:601 | `0` → `1` | G | tests/mutation_found/test_ledger_boundaries.py (1-cent unmatched payment) |
| 337 | ledger/api.py:725 | `require_aware(at, "at")` → `pass` | G | tests/mutation_found/test_ledger_boundaries.py (naive time to revoke_authorization) |
| 417 | ledger/api.py:905 | `0` → `1` | G | tests/mutation_found/test_ledger_boundaries.py (1-cent statement line) |
| 771 | scheduler/charging.py:337 | `method.kind is MethodKind.CARD` → `(method.kind is not MethodKind.CARD)` | G | tests/mutation_found/test_scheduler_card_facts.py |
| 790 | scheduler/charging.py:443 | `gift.due_date or local_date(gift.created_at, zone)` → `(gift.due_date and local_date(gift.created_at, zone))` | O | LOW: retry_limit for a gift created on another day than its due date never tested |
| 863 | scheduler/repository.py:140 | `0` → `1` | O | LOW: cover_fee flag for a 1-cent covered fee (DB check would refuse under the mutant) |
| 878 | scheduler/repository.py:241 | `0` → `1` | O | LOW: as 863, in write_terms |
| 910 | scheduler/repository.py:423 | `return done.rowcount == 1` → `return None` | E | finish_run's return value is ignored by both callers |
| 911 | scheduler/repository.py:423 | `done.rowcount == 1` → `(done.rowcount != 1)` | E | as 910 |
| 912 | scheduler/repository.py:423 | `1` → `0` | E | as 910 |
| 958 | scheduler/resolver.py:182 | `True` → `False` | R | re-check of an unknown attempt under FOR UPDATE |
| 961 | scheduler/resolver.py:191 | `True` → `False` | R | orphan re-check lock |
| 978 | scheduler/resolver.py:232 | `state.newly_set_aside` → `not (state.newly_set_aside)` | G | tests/mutation_found/test_scheduler_set_aside_alerts.py (resolver) |
| 981 | scheduler/resolver.py:241 | `gift.schedule_id is None or gift.payment_method_id is None` → `(gift.schedule_id is None and gift.payment_method_id is None)` | O | LOW, unverified: resolver's 'not a scheduled charge' guard with only one of schedule/method missing |
| 1075 | scheduler/runner.py:207 | `now - running.started_at < STALE_RUN_AFTER` → `(now - running.started_at <= STALE_RUN_AFTER)` | O | LOW: a running run exactly STALE_RUN_AFTER old |
| 1131 | scheduler/runner.py:319 | `state.newly_set_aside` → `not (state.newly_set_aside)` | G | tests/mutation_found/test_scheduler_set_aside_alerts.py (runner) |
| 1136 | scheduler/runner.py:327 | `True` → `False` | R | orphan re-check lock |
| 1140 | scheduler/runner.py:339 | `gift.status is not GiftStatus.FAILED or gift.next_attempt_on is None` → `(gift.status is not GiftStatus.FAILED and gift.next_attempt_on is None` | R | _expire re-check after the listing query |
| 1156 | scheduler/runner.py:376 | `s.status is ScheduleStatus.ACTIVE and s.next_due_date is not None and ` → `(s.status is ScheduleStatus.ACTIVE or s.next_due_date is not None or s` | R | _is_due re-check after lock; masked by the due-schedules query (see SQL 100028) |
| 1217 | scheduler/runner.py:510 | `self._mine(conn)` → `pass` | R | _mine() run-ownership re-check; needs a concurrent later run |
| 1223 | scheduler/runner.py:519 | `gift.status is not GiftStatus.FAILED or not ( gift.next_attempt_on and` → `(gift.status is not GiftStatus.FAILED and (not (gift.next_attempt_on a` | R | _existing re-check after lock; the listing query already filters |
| 1226 | scheduler/runner.py:520 | `gift.next_attempt_on and gift.next_attempt_on <= self.run_date` → `(gift.next_attempt_on or gift.next_attempt_on <= self.run_date)` | R | as 1223 |
| 1263 | scheduler/runner.py:585 | `True` → `False` | R | _still_started lock |
| 1273 | scheduler/runner.py:612 | `on is None` → `not (on is None)` | G | tests/mutation_found/test_scheduler_retry_not_sent.py |
| 1287 | scheduler/schedules.py:55 | `amount <= 0 or not 0 <= fee_cover <= amount` → `(amount <= 0 and (not 0 <= fee_cover <= amount))` | G | tests/mutation_found/test_scheduler_schedule_rules.py |
| 1288 | scheduler/schedules.py:55 | `amount <= 0` → `(amount < 0)` | E | amount 0 is refused by Limits (min_gift_cents > 0 in Limits and in the DB) |
| 1290 | scheduler/schedules.py:55 | `0` → `1` | G | tests/mutation_found/test_scheduler_schedule_rules.py |
| 1294 | scheduler/schedules.py:55 | `0 <= fee_cover <= amount` → `(0 <= fee_cover < amount)` | G | tests/mutation_found/test_scheduler_schedule_rules.py |
| 1297 | scheduler/schedules.py:56 | `raise InvalidInput("a schedule's gift is above zero and its covered fe` → `pass` | G | tests/mutation_found/test_scheduler_schedule_rules.py |
| 1313 | scheduler/schedules.py:84 | `today <= start_date <= today + MAX_START_AHEAD` → `(today <= start_date < today + MAX_START_AHEAD)` | G | tests/mutation_found/test_scheduler_schedule_rules.py (an existing test calls 2027-12-01 'the last day allowed'; it is 2027-12-02) |
| 1328 | scheduler/schedules.py:118 | `last > after` → `(last >= after)` | E | last == after gives after = last either way |
| 1355 | scheduler/schedules.py:213 | `raise Conflict("only a paused schedule can be resumed")` → `pass` | E | masked: a blocked or cancelled schedule has a revoked authorization, a pending one no method; both Conflict |
| 1413 | scheduler/service.py:29 | `1` → `0` | O | LOW: GiverSchedule read from a wrong column not noticed on the giver's own pages |
| 1460 | scheduler/settle.py:162 | `attempt.status is AttemptStatus.NOT_SENT and deps.ledger.get_gift(conn` → `(attempt.status is AttemptStatus.NOT_SENT or deps.ledger.get_gift(conn` | O | LOW: settle classification of a not_sent attempt on a gift that is not failed |
| 1469 | scheduler/settle.py:189 | `found.sort(key=lambda pair: (pair[0].started_at, str(pair[0].id)))` → `pass` | O | LOW: settle list order never asserted with two items |
| 1529 | scheduler/settle.py:379 | `asked.attempt.failure_code or FailureCode.OTHER` → `(asked.attempt.failure_code and FailureCode.OTHER)` | O | LOW: person-settled requires_action attempt with no failure code |
| 1535 | scheduler/settle.py:399 | `kind is MethodKind.CARD` → `(kind is not MethodKind.CARD)` | O | LOW: funding on a gift settled by a person not asserted |
| 1537 | scheduler/settle.py:404 | `payment.succeeded_at or payment.created_at` → `(payment.succeeded_at and payment.created_at)` | O | MEDIUM: a person-settled payment's succeeded_at (dates the gift) not asserted; mutant records created_at |
| 1538 | scheduler/settle.py:406 | `method is None` → `(method is not None)` | O | LOW: settled gift without a saved method |
| 1539 | scheduler/settle.py:407 | `payment.funding or (None if method is None else method.funding)` → `(payment.funding and (None if method is None else method.funding))` | O | LOW: as 1535 |
| 1547 | checkout/repository.py:41 | `500` → `501` | O | LOW: BATCH=500 sweep limit never reached |
| 1570 | checkout/repository.py:217 | `14` → `15` | E | NewType is the identity: ProviderAccountId(None) is None, so testing another column for None changes nothing |
| 1579 | checkout/repository.py:229 | `1` → `0` | E | as 1570, for PaymentMethodId |
| 1637 | checkout/rules.py:120 | `len(email) > MAX_EMAIL_LENGTH` → `(len(email) >= MAX_EMAIL_LENGTH)` | G | tests/mutation_found/test_checkout_plan_rules.py |
| 1659 | checkout/rules.py:143 | `request.method_kind is None` → `(request.method_kind is not None)` | G | tests/mutation_found/test_checkout_plan_rules.py |
| 1682 | checkout/rules.py:161 | `start - today > MAX_START_AHEAD` → `(start - today >= MAX_START_AHEAD)` | G | tests/mutation_found/test_checkout_plan_rules.py |
| 1755 | checkout/service.py:515 | `0` → `1` | O | LOW: covers_fee flag on the hosted page for a 1-cent cover |
| 1773 | checkout/service.py:594 | `self._reads.lock_reference(conn, tenant_id, str(gift_id))` → `pass` | R | reference lock in _abandon |
| 1778 | checkout/service.py:600 | `schedule is not None and schedule.status is ScheduleStatus.PENDING_SET` → `(schedule is not None or schedule.status is ScheduleStatus.PENDING_SET` | R | pending-setup re-check in _abandon; the listing query already filters |
| 1862 | checkout/service.py:752 | `gift.status is gift_to or not gift_transition_allowed(gift.status, gif` → `(gift.status is gift_to and (not gift_transition_allowed(gift.status, ` | R | re-check before move_gift; the ledger is idempotent for the same status |
| 1877 | checkout/service.py:785 | `return False` → `return None` | E | None and False are both falsy; every caller tests truthiness |
| 1919 | checkout/service.py:885 | `log.warning("checkout: a page that is not schedule %s's names it", sch` → `pass` | E | logging only |
| 1951 | checkout/service.py:935 | `schedule is None or schedule.status is not ScheduleStatus.PENDING_SETU` → `(schedule is None and schedule.status is not ScheduleStatus.PENDING_SE` | R | re-check of the schedule's status after reading it |
| 1956 | checkout/service.py:936 | `False` → `True` | O | LOW: (changed, refused) flags when the schedule is no longer pending |
| 1982 | checkout/service.py:971 | `state.kind is MethodKind.BANK and state.mandate_ref is None` → `(state.kind is MethodKind.BANK or state.mandate_ref is None)` | O | LOW: a card method with no mandate takes the bank-mandate path under the mutant; only the fake answers |
| 1997 | checkout/service.py:998 | `raise Conflict("the schedule's authorization names another method")` → `pass` | E | masked: scheduler.activate_schedule refuses an authorization that names another method (Conflict) |
| 2077 | checkout/service.py:1183 | `False` → `True` | O | LOW: sweep 'troubled' flag after abandoning a start |
| 2081 | checkout/service.py:1187 | `gift.schedule_id is not None` → `(gift.schedule_id is None)` | O | LOW: wants_method on a replayed sweep |
| 2097 | checkout/service.py:1219 | `schedule.setup_checkout_ref is None or account_id is None` → `(schedule.setup_checkout_ref is None and account_id is None)` | O | LOW: sweep replay of a set-up page that has a ref but no account |
| 2121 | checkout/service.py:1254 | `self._reads.lock_reference(conn, tenant_id, str(schedule_id))` → `pass` | R | reference lock in _sweep_ready |
| 2123 | checkout/service.py:1258 | `schedule.status is not ScheduleStatus.PENDING_SETUP or authorization i` → `(schedule.status is not ScheduleStatus.PENDING_SETUP and authorization` | R | _sweep_ready re-check after lock; the listing query already filters |
| 2182 | checkout/service.py:1350 | `settings.profile.phone or "the church office"` → `(settings.profile.phone and 'the church office')` | O | MEDIUM: the church phone in a change's authorization wording (the legal text, D27) is not asserted; the mutant writes 'the church office' |
| 2209 | checkout/service.py:1395 | `fee > request.amount_cents` → `(fee >= request.amount_cents)` | O | LOW: a covered fee exactly equal to the gift (needs a church minimum <= 31 cents) |
| 2217 | checkout/service.py:1431 | `customer_ref is not None` → `not (customer_ref is not None)` | O | LOW: storing the customer at completion is a no-op since decision 5 stores it at start; untested either way |
| 2239 | checkout/service.py:1474 | `log.warning("checkout: a payment for gift %s was recorded as unmatched` → `pass` | E | logging only |
| 2242 | checkout/service.py:1476 | `return False` → `return None` | E | None and False are both falsy; every caller tests truthiness |
| 2341 | checkout/wording.py:110 | `100` → `101` | E | ordinal(day) is called with days 1..31 only; day % 100 == day % 101 there |
| 2408 | checkout/wording.py:168 | `terms.amount_cents <= 0` → `(terms.amount_cents < 0)` | E | amount 0 is refused by the limits and plan_gift before the wording |
| 2410 | checkout/wording.py:168 | `0` → `1` | O | LOW: wording for a 1-cent gift (below every minimum in use) |
| 2414 | checkout/wording.py:168 | `0 <= terms.fee_cover_cents <= terms.amount_cents` → `(0 <= terms.fee_cover_cents < terms.amount_cents)` | O | LOW: wording for a covered fee equal to the gift |
| 2472 | webhooks/apply.py:286 | `return CheckoutReadAhead()` → `return None` | O | LOW: read-ahead for a checkout result that is not complete |
| 2475 | webhooks/apply.py:292 | `payment is not None and payment.status is PaymentStatus.FAILED` → `(payment is not None or payment.status is PaymentStatus.FAILED)` | O | LOW: read-ahead for a page with no payment |
| 2485 | webhooks/apply.py:303 | `return CheckoutReadAhead(payment=payment, method_error=found.code)` → `return None` | O | LOW-MEDIUM: a saved method the processor cannot read (method_error) on completion via webhook |
| 2524 | webhooks/apply.py:399 | `self._complete_checkout(ctx, result)` → `pass` | O | LOW: completing the checkout from a payment event before the checkout event |
| 2542 | webhooks/apply.py:444 | `payment.failure_code or FailureCode.OTHER` → `(payment.failure_code and FailureCode.OTHER)` | O | LOW: held bank debit canceled with no failure code |
| 2558 | webhooks/apply.py:462 | `attempt is None and target.gift_status is _SUCCEEDED` → `(attempt is None or target.gift_status is _SUCCEEDED)` | O | LOW: money on an attempt no longer open (review F9) branch conditions |
| 2574 | webhooks/apply.py:481 | `attempt is None and gift.status is GiftStatus.FAILED and self._not_sen` → `(attempt is None or gift.status is GiftStatus.FAILED or self._not_sent` | O | LOW: late-money branch conditions |
| 2584 | webhooks/apply.py:503 | `gift.status is GiftStatus.SUCCEEDED and payment.status is PaymentStatu` → `(gift.status is GiftStatus.SUCCEEDED or payment.status is PaymentStatu` | O | LOW: after_success when the gift is not succeeded |
| 2600 | webhooks/apply.py:545 | `payment.status is not PaymentStatus.FAILED or payment.attempt_referenc` → `(payment.status is not PaymentStatus.FAILED and payment.attempt_refere` | O | LOW: _would_free with a payment that is not failed |
| 2608 | webhooks/apply.py:551 | `attempt.gift_id == gift.id and attempt.status in OPEN_ATTEMPT_STATUSES` → `(attempt.gift_id == gift.id or attempt.status in OPEN_ATTEMPT_STATUSES` | O | LOW: _would_free with an attempt of another gift |
| 2651 | webhooks/apply.py:634 | `return False` → `return None` | E | None and False are both falsy; every caller tests truthiness |
| 2668 | webhooks/apply.py:656 | `self._email_giver( ctx, gift, TemplateKind.GIFT_FAILED,` → `pass` | E | masked: the scheduler's after_failure queues the same gift_failed email under the same key |
| 2681 | webhooks/apply.py:691 | `return False` → `return None` | E | None and False are both falsy; every caller tests truthiness |
| 2708 | webhooks/apply.py:770 | `gift.status is not GiftStatus.SUCCEEDED` → `(gift.status is GiftStatus.SUCCEEDED)` | O | LOW: a correction for a gift not yet in our books (fetch-and-apply path) |
| 2714 | webhooks/apply.py:777 | `raise Conflict("a correction for a gift that has not succeeded")` → `pass` | E | masked: ledger.record_adjustment raises the same Conflict for a gift that has not succeeded |
| 2747 | webhooks/apply.py:861 | `ctx.event is None` → `(ctx.event is not None)` | G | tests/mutation_found/test_webhooks_correction_time.py |
| 2772 | webhooks/apply.py:929 | `raise InvalidInput("no target for this payment")` → `pass` | E | unreachable (pragma: no cover) |
| 2778 | webhooks/apply.py:944 | `payment.method_kind or gift.method_kind` → `(payment.method_kind and gift.method_kind)` | O | LOW: payment with no method kind falls back to the gift's |
| 2791 | webhooks/repository.py:53 | `len(event.object_ref) <= MAX_REF_LENGTH` → `(len(event.object_ref) < MAX_REF_LENGTH)` | O | LOW: object_ref of exactly 200 characters |
| 2798 | webhooks/repository.py:116 | `raise RuntimeError("the event row vanished")` → `pass` | E | unreachable: provider_events rows are never deleted |
| 2835 | webhooks/service.py:203 | `log.info("webhook refused: event %s cannot be recorded", event.event_i` → `pass` | E | logging only |
| 2852 | webhooks/service.py:235 | `log.info("webhook event %s (%s): skipped", event.event_id, event.type)` → `pass` | E | logging only |
| 2890 | webhooks/service.py:345 | `log.info("events catch-up already running for a church; not starting a` → `pass` | E | logging only |
| 2941 | webhooks/service.py:485 | `self._mark_retried(conn, subject, now)` → `pass` | O | LOW: a held payment that needs a fetch is not marked retried (tried every pass instead of tomorrow) |
| 3270 | reconcile/repository.py:381 | `5` → `6` | O | LOW: deposit line fund_id read from a wrong column not asserted |
| 3273 | reconcile/repository.py:382 | `6` → `7` | O | LOW: deposit line giver_id read from a wrong column not asserted |
| 3283 | reconcile/repository.py:410 | `3` → `4` | O | LOW: card_brand read from a wrong column in matching |
| 3434 | reconcile/service.py:237 | `True` → `False` | R | rate_check read FOR UPDATE |
| 3480 | reconcile/service.py:340 | `stuck_items.resolve( conn, kind=StuckKind.PAYOUT_ACCOUNT, subject_id=s` → `pass` | O | LOW: a visited account's stuck item is not resolved |
| 3590 | reconcile/service.py:635 | `2` → `3` | O | LOW: sign-off row column swap not asserted |
| 3591 | reconcile/service.py:637 | `100` → `101` | O | LOW: list_payouts default limit |
| 3615 | reconcile/service.py:685 | `raise Conflict("only an active church user can sign off a month")` → `pass` | O | LOW: sign-off by an inactive user; authz refuses first in the app, the service's own check is untested |
| 3707 | reconcile/service.py:891 | `summary.created_at <= now - PAYOUT_SETTLE` → `(summary.created_at < now - PAYOUT_SETTLE)` | O | LOW: a payout exactly PAYOUT_SETTLE old |
| 3862 | authz/deposits.py:284 | `0` → `1` | O | MEDIUM, unverified: deposit planner's unsettled-cell key (small-group protection); no oracle example tells |
| 3863 | authz/deposits.py:284 | `1` → `0` | O | MEDIUM, unverified: as 3862 |
| 3897 | authz/deposits.py:334 | `return False` → `return None` | E | None and False are both falsy; every caller tests truthiness |
| 3910 | authz/deposits.py:342 | `return False` → `return None` | E | None and False are both falsy; every caller tests truthiness |
| 3943 | authz/deposits.py:486 | `not decided` → `not (not decided)` | O | LOW: payouts decided before, when none are |
| 3953 | authz/deposits.py:501 | `True` → `False` | O | LOW: Payout(..., True) flag not read by the plan's tests |
| 4144 | authz/roles.py:165 | `when > at` → `(when >= at)` | O | LOW: a grant effective exactly now listed as pending |
| 4164 | authz/roles.py:186 | `steward and granter is not None` → `(steward or granter is not None)` | O | LOW, unverified: the mutant adds steward checks to other grants (stricter) |
| 4183 | authz/roles.py:219 | `role is Role.OFFICER and row[0] <= at` → `(role is Role.OFFICER or row[0] <= at)` | O | LOW: removing a non-officer role from the last officer would be refused |
| 4218 | authz/totals.py:140 | `0` → `1` | O | LOW: display order of cells without a quarter or month |
| 4262 | authz/totals.py:226 | `0` → `1` | O | MEDIUM, unverified: totals planner takes the previous snapshot's funds from another key column |
| 4323 | audit/export.py:54 | `True` → `False` | O | LOW: export line ascii flag |
| 4378 | audit/export.py:167 | `raise InvalidInput("not an audit export")` → `pass` | E | masked: a header without the format has no tenant_id; parsing refuses with InvalidInput, unverified |
| 4400 | audit/log.py:117 | `50` → `51` | O | LOW: default read limit 50 |
| 4404 | audit/log.py:119 | `1 <= limit <= MAX_READ` → `(1 < limit <= MAX_READ)` | O | LOW: limit=1 boundary |
| 4506 | audit/writer.py:82 | `format_instant(occurred_at)` → `pass` | G | tests/mutation_found/test_audit_naive_time.py |
| 4565 | vault/keys.py:201 | `row or (0,)` → `(row and (0,))` | E | count(*) always returns one row |
| 4566 | vault/keys.py:201 | `0` → `1` | E | as 4565 |
| 4587 | vault/keys.py:261 | `lock_church_keys(conn, tenant_id)` → `pass` | R | church key lock |
| 4592 | vault/keys.py:272 | `log.info("re-wrapped %d data keys for church %s at %s", done, tenant_i` → `pass` | E | logging only |
| 4611 | vault/local.py:72 | `len(set(key)) < 8` → `(len(set(key)) <= 8)` | G | tests/mutation_found/test_vault_master_key_rule.py |
| 4613 | vault/local.py:72 | `8` → `9` | G | tests/mutation_found/test_vault_master_key_rule.py |
| 4619 | vault/local.py:95 | `32` → `33` | O | LOW: HKDF length of the service MAC key; no known-answer test |
| 4652 | vault/rotation.py:96 | `100` → `101` | O | LOW: default batch 100 |
| 4659 | vault/rotation.py:155 | `log.info("new seal key version %d for church %s", version, tenant_id)` → `pass` | E | logging only |
| 4661 | vault/rotation.py:169 | `lock_church_keys(conn, tenant_id)` → `pass` | R | church key lock |
| 4667 | vault/rotation.py:176 | `count` → `not (count)` | E | logging only |
| 4676 | vault/rotation.py:212 | `log.info("re-indexed %d rows (%s) for church %s", count, reindexer.nam` → `pass` | E | logging only |
| 4681 | vault/rotation.py:216 | `log.info("new index key version %d for church %s", version, tenant_id)` → `pass` | E | logging only |
| 4725 | tenancy/admin.py:224 | `policy is not None and policy != before.policy` → `(policy is not None or policy != before.policy)` | G | tests/mutation_found/test_tenancy_policy_alert.py |
| 4730 | tenancy/admin.py:253 | `conn.execute(_PROPOSAL_LOCK, (str(tenant_id),))` → `pass` | R | proposal advisory lock |
| 4743 | tenancy/admin.py:290 | `at >= expires_at` → `(at > expires_at)` | O | LOW: a proposal read at exactly its expiry |
| 4747 | tenancy/admin.py:300 | `1` → `0` | E | at most one proposal is pending at a time (proposal lock), so [-1] == [0] |
| 4748 | tenancy/admin.py:313 | `conn.execute(_PROPOSAL_LOCK, (str(tenant_id),))` → `pass` | R | proposal advisory lock |
| 4813 | tenancy/admin.py:573 | `return loaded` → `return None` | O | LOW: audit data of a policy proposal not asserted |
| 4842 | tenancy/repository.py:180 | `conn.execute(ADVISORY_XACT_LOCK, (lock_text(LockName.TENANT_STATUS, te` → `pass` | R | tenant status advisory lock |
| 4996 | tenancy/service.py:235 | `check_slug(slug)` → `pass` | O | LOW: create_church without check_slug (the DB check on slug probably refuses with a raw error) |
| 5042 | tenancy/service.py:332 | `raise InvalidInput("unknown time zone")` → `pass` | E | masked: check_time_zone_here refuses names Python does not know; a zone known to Python but not PostgreSQL is untested |
| 5077 | core/money.py:65 | `return BasisPoints(rate)` → `return None` | G | tests/mutation_found/test_core_money_time.py |
| 5100 | core/money.py:114 | `((net + fixed + 1) * BASIS_POINTS_PER_WHOLE + divisor - 1) // divisor` → `(((net + fixed + 1) * BASIS_POINTS_PER_WHOLE + divisor - 1) * divisor)` | E | high is only an upper bound for the binary search; a larger one gives the same answer |
| 5101 | core/money.py:114 | `(net + fixed + 1) * BASIS_POINTS_PER_WHOLE + divisor - 1` → `((net + fixed + 1) * BASIS_POINTS_PER_WHOLE + divisor + 1)` | E | as 5100 |
| 5106 | core/money.py:114 | `1` → `0` | E | proved: ceil((net+fixed)/(1-p)) still gives T(1-p) > net+fixed-1/2, enough; a 108,000-case sweep agrees |
| 5107 | core/money.py:114 | `1` → `0` | E | proved likewise for floor((net+fixed+1)/(1-p)) |
| 5125 | core/clock.py:37 | `instant.tzinfo is None or instant.utcoffset() is None` → `(instant.tzinfo is None and instant.utcoffset() is None)` | G | tests/mutation_found/test_core_money_time.py |
| 5132 | core/clock.py:53 | `delta < timedelta(0)` → `(delta <= timedelta(0))` | G | tests/mutation_found/test_core_money_time.py |
| 5139 | core/clock.py:61 | `target < self._now` → `(target <= self._now)` | G | tests/mutation_found/test_core_money_time.py |
| 100000 | ledger/repository.py:48 | FUND_STATUS_FOR_UPDATE: drop FOR UPDATE | E | masked: migration 0006 funds_archive_guard refuses the archive in the race, same words (C7) |
| 100003 | ledger/repository.py:341 | unmatched payment lock: drop FOR UPDATE | E | masked: unmatched_payments_guard refuses a second decision -> Conflict; race test in tests/mutation_found/test_ledger_locks.py passes on both |
| 100004 | ledger/repository.py:358 | authorization lock: drop FOR UPDATE | G | tests/mutation_found/test_ledger_locks.py (revoke and attach at once) |
| 100009 | ledger/repository.py:375 | TOTALS_BY_FUND: drop status = succeeded | E | effective_date is set only by the ledger on success and never changes after (gifts trigger), so an effective date in range implies succeeded. No DB check enforces the converse |
| 100010 | ledger/repository.py:399 | STATEMENT_LINES: drop status = succeeded | E | as 100009 (STATEMENT_LINES) |
| 100017 | ledger/repository.py:454 | PAID_BREAKDOWN: < year_end -> <= | O | LOW: PAID_BREAKDOWN at exactly local midnight of 1 January not tested |
| 100021 | ledger/repository.py:258 | NEVER_CONFIRMED_ATTEMPTS: drop g.status = failed | O | LOW: NEVER_CONFIRMED_ATTEMPTS never tested with a not_sent attempt whose gift moved on from failed |
| 100026 | scheduler/repository.py:164 | schedule lock: drop FOR UPDATE | R | schedule FOR UPDATE |
| 100028 | scheduler/repository.py:260 | due schedules: drop status = active | E | masked by the _is_due re-check after lock (see 1156) |
| 100029 | scheduler/repository.py:271 | schedules by method: drop FOR UPDATE | R | FOR UPDATE on schedules by method |
| 100031 | scheduler/repository.py:308 | retries due: drop status = failed | E | gifts check (next_attempt_on is null or status = 'failed') makes the filter redundant |
| 100032 | scheduler/repository.py:340 | open gifts of schedule: drop FOR UPDATE | R | FOR UPDATE OF g |
| 100033 | scheduler/repository.py:356 | stale started attempts: < -> <= | O | LOW: orphan cut-off at exactly the boundary instant |
| 100035 | scheduler/repository.py:408 | running run lock: drop FOR UPDATE | R | running-run FOR UPDATE |
| 100037 | scheduler/repository.py:478 | authorization check: drop revoked_at is null | G | tests/mutation_found/test_scheduler_change_authorization.py |
| 100038 | scheduler/repository.py:479 | authorization check: drop recurring kind | E | a one-time authorization carries no schedule_id (ledger refuses one), so schedule_id = %s excludes it |
| 100049 | webhooks/repository.py:73 | event lock: drop FOR UPDATE | E | the apply step re-locks the row with _LOCK_ROW and re-reads its outcome (dropping that lock is killed) |
| 100052 | reconcile/repository.py:226 | payout status change: drop ON CONFLICT | O | MEDIUM: the same payout status change seen twice is never tested (a unique violation under the mutant) |
| 100055 | reconcile/repository.py:561 | month totals payouts: < end -> <= | O | MEDIUM: month totals: a payout arriving on the 1st of the next month would count in the month signed |
| 100056 | reconcile/repository.py:570 | month totals by category: drop category <> payout | O | MEDIUM: month totals by category: the payout line itself would be counted |
| 100057 | reconcile/repository.py:579 | month totals by fund: < end -> <= | O | MEDIUM: as 100055, by fund |
| 100058 | reconcile/repository.py:186 | oldest open arrival: >= -> > | O | LOW: oldest open arrival on exactly not_before |
| 100060 | reconcile/repository.py:70 | tenant check: drop not app_is_service() | E | RLS on tenants already decides for a service transaction, unverified |
| 100067 | authz/deposits.py:375 | undecided lines: drop not-yet-decided filter | O | MEDIUM: undecided deposit lines would include payouts already decided (the table's key refuses a second decision) |
| 100071 | tenancy/repository.py:108 | has succeeded gift: drop status | O | LOW-MEDIUM: 'time zone fixed once a gift has succeeded' would also fix it after any unsucceeded gift |
| 100072 | tenancy/admin.py:98 | settings lock: drop FOR UPDATE | R | settings FOR UPDATE |
| 100073 | vault/keys.py:88 | tenant keys: drop tenant_id filter | E | RLS on tenant_keys (tenant_id = app_tenant_id()) gives the same rows |
| 100075 | vault/keys.py:140 | current key: drop retired_at is null | E | order by version desc limit 1 already takes the newest; retired keys are older |
| 100077 | vault/keys.py:248 | retire old keys: drop tenant_id | E | RLS on tenant_keys limits the update to the church |
