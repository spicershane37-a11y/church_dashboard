# P03 hand-back: Ledger (`giving/src/giving/ledger/`)

Builder: one Claude Opus session, 2026-12-05, Phase 1, on branch
`worktree-agent-a4c425d17432ad69a` (not pushed; no pull request). Built on the foundations
at `77ed73f`. Implements `contracts.ledger.LedgerApi` (BUILD.md section 6, P03;
`docs/dev/package-contracts.md`, P03).

## 1. What was built

| File | What it is |
|---|---|
| `src/giving/ledger/__init__.py` | Exports `Ledger`. |
| `src/giving/ledger/machine.py` | The gift status machine written out: all 49 `(from, to)` pairs, allowed or refused, each with its reason (`GIFT_MOVE_TABLE`); which event reason may explain a move to which status (`REASON_TARGETS`, `REASON_SOURCES`); `check_gift_move`, `check_reason`. |
| `src/giving/ledger/api.py` | `Ledger`, the `LedgerApi` implementation: funds, gifts, `move_gift`, attempts, the resolver's bookkeeping, adjustments, unmatched payments, authorizations, totals, statement lines. |
| `src/giving/ledger/repository.py` | Every SQL statement the ledger runs and the row-to-record functions (decision D4). No statement names a church or reads the database clock. |
| `src/giving/ledger/_db.py` | `church_of(conn)` (the church of this `tenant_tx`), `savepoint`/`refusals` (database refusals become `NotFound`/`Conflict`/`InvalidInput` without poisoning the caller's transaction), `require_aware`, `returned`. |
| `tests/unit/ledger/test_ledger_machine.py` | The table equals the contract pair for pair, covers all 49 pairs once; every reason is placed; every allowed move has a reason. |
| `tests/unit/ledger/test_ledger_db_helpers.py` | Error translation hides values; other database errors pass through. |
| `tests/integration/ledger/support.py` | Test church, a stand-in for P02's `seal`/`open_sealed` (binds church and purpose, reversible, not encryption), helpers. |
| `tests/integration/ledger/test_ledger_gifts.py` | Creation, every allowed path, **every illegal move refused by the ledger before the database (19 cases) and by the database too (19 cases, both the gift update and the event insert, each matching the database's message)** (corrected in the fix phase, review L6: 42 moves to another status less 23 allowed), how a gift was paid, effective dates in the church zone, look-ups, pagination, a source scan that only `move_gift` sets a gift's status. |
| `tests/integration/ledger/test_ledger_attempts.py` | Derived attempts, one open at a time (also under two concurrent workers), finishing, the resolver's bookkeeping, what comes due. |
| `tests/integration/ledger/test_ledger_adjustments.py` | Corrections never alter a gift row (examples and a Hypothesis test), sign, size, repeats; unmatched payments recorded and decided once. |
| `tests/integration/ledger/test_ledger_authorizations.py` | Sealed text, hash, key version; method named once; revoked once; tampered hash refused. |
| `tests/integration/ledger/test_ledger_funds_and_totals.py` | Funds; totals by fund and period; statement lines. |
| `tests/property/ledger/test_ledger_totals_property.py` | Any sequence of legal moves and corrections leaves `totals_by_fund` equal to the totals worked out from `gift_events`, and to a model; the database's deferred checks are forced and pass. |
| `tests/tenancy/ledger/test_ledger_separation.py` | Twelve calls naming another church's rows are all `NotFound`; lists and totals show nothing of it; the ledger refuses to run outside one church's transaction. |

## 2. What was not built, and why

- No migration, no change to `contracts/`, `core/`, `db/` or the fixtures (frozen).
- No real sealing: P02 owns it. The ledger takes P02's `seal` and `open_sealed` at
  construction; the tests use a stand-in.
- No caller of the ledger (checkout, scheduler, webhooks, reconcile): other packages.
- No per-gift sum bound on adjustments (overlapping corrections): left to P08's self-check,
  as decided in `phase0-fixes.md` (H3, L11). Each single adjustment is checked.
- `mutmut` was not run (Phase 3).

## 3. Contract problems

None blocked the build. Each is handled inside the package and should be looked at by
whoever owns the contracts.

1. **The ledger is never told which church it works for.** `LedgerApi` methods take only
   `conn`, but every insert needs `tenant_id` (no column default) and `seal` needs the
   `tenant_id`. The ledger reads it with `select id from tenants`, which in a church's own
   transaction returns exactly its own row (D31) and in anything else returns none or many
   (refused with `DatabaseError`). Nothing names `app.tenant_id`. Suggest a
   `giving.db.current_tenant(conn)` helper so every package does the same.
2. **`record_authorization` and `authorization_text` get a `KeyVault` but need P02's
   `seal`/`open_sealed` functions**, which the ledger may not import. Solved by
   construction: `Ledger(seal=..., open_sealed=...)` (typed by `contracts.vault.SealFunction`
   and `OpenFunction`). The integrator must wire it (section 7).
3. **`set_checkout_ref` and `set_next_attempt` take no time**, but `gifts.updated_at` has no
   default and the database clock may not be read. These two leave `updated_at` as it was.
   A later contract version could add `at`.
4. **`authorizations.schedule_id` has no foreign key.** The ledger checks the schedule
   exists and is the same giver's (`NotFound` otherwise) before sealing anything.
5. **`unmatched_payments` has no guard against deciding twice** (the grant allows updating
   `status`, `resolution_code`, `resolved_at`, `resolved_by` at will). The ledger refuses a
   second decision (`Conflict`); the database does not.
6. **`Funding` says bank accounts are `unknown`, but `gifts` requires `funding` and
   `card_brand` to be null for bank gifts.** The ledger stores both as null for a bank
   payment whatever `PaymentFacts` says.
7. **Reason codes have meanings in comments only.** The ledger enforces them
   (`machine.REASON_TARGETS`): see section 4. If another package needs a pairing that is
   refused, the table is the one place to change.
8. Several behaviours the contract leaves open are decided in section 4 (what "due" means
   for unknown attempts, repeat calls, what `gifts_cents` counts).
9. Not a contract problem but worth knowing: `tests/fixtures/factories.move_gift` sets
   `effective_date` to the UTC date, not the church's date. Only fixture data; the ledger
   uses `effective_date_for`.

## 4. Assumptions other packages must share

**Moves (`move_gift`).**

- Reasons and the moves they explain: `checkout_opened` to pending; `processor_accepted` to
  processing; `payment_succeeded` to succeeded; `payment_failed` to failed;
  `outcome_unknown` to unknown; `checkout_expired`, `giver_cancelled`,
  `schedule_cancelled`, `payment_method_blocked`, `not_wanted_at_charge_time`,
  `switched_off`, `over_daily_ceiling` to cancelled; `resolver_found_payment` from unknown
  to pending, processing, succeeded or failed; `resolver_not_sent` from unknown to failed;
  `person_decided` from unknown to succeeded, failed or cancelled; `gift_created` never (only
  `create_gift`). Anything else is `InvalidInput`.
- A move to the status the gift already has returns it unchanged, whatever the reason or
  payment (a repeated webhook is harmless).
- `payment` may come with any move except to unknown or cancelled; it is recorded
  (payment ref, method kind, method, card funding and brand) on every move that carries it,
  so a webhook can find a `processing` bank gift by `gift_by_payment_ref` later. A gift
  `processing` with one payment refuses a different payment (`Conflict`): the caller records
  an unmatched payment. A gift whose `method_kind` was fixed (cover the fee) refuses a
  payment by another method (`Conflict`).
- While a gift is `processing` or `unknown`, a different payment method is `Conflict`; a
  method learned only then is not recorded (the database forbids changing it in flight).
- Every move clears `next_attempt_on`; after a move to failed the scheduler sets it with
  `set_next_attempt`.

**Attempts.** Started only on created, pending or failed gifts with no open attempt, under
the gift's row lock. `finish_attempt` with the status the attempt already has returns it
unchanged (a different failure code is `Conflict`); a different payment ref is `Conflict`;
`expired` only for checkout attempts. Leaving `unknown` clears `next_check_at` and
`needs_person` (the database requires it). `record_unknown_check` counts a check;
`needs_person`, once true, stays true while unknown. **Due** (`unknown_attempts_due`): unknown
and either `next_check_at <= now`, or no `next_check_at` and no person flagged yet; oldest
first. So a fresh unknown attempt is due at once, and the resolver stops a flagged attempt
by passing `next_check_at=None`. `set_checkout_ref` also names the gift's open checkout
attempt; naming the same checkout again changes nothing; a final gift's checkout cannot
change.

**Corrections.** Signs from `ADJUSTMENT_SIGN`, never zero (`InvalidInput`); only on a
succeeded gift and never larger than its total (`Conflict`); the same `(kind, ref)` again
returns `None` if gift and amount match, else `Conflict`. Unmatched payments: recorded once
(`False` after), decided once (`Conflict` after).

**Authorizations.** Empty text is refused; recurring kinds need a schedule of the same
giver. The method is named once (same again: no change; another: `Conflict`; on a revoked
authorization: `Conflict`). Revoking again changes nothing (the first time and reason stand).
`authorization_text` refuses text whose SHA-256 does not match (`Conflict`).

**Funds.** Names and descriptions are trimmed; an empty description is stored as none.
Names are unique per church whatever their case (`Conflict`). An archived fund takes no new
**unscheduled** gift; gifts on existing schedules continue. What archiving a fund does to
its schedules is for P01/P06 to decide.

**Totals and statements.** `gifts_cents` counts each succeeded gift's **total** (the covered
fee included), by `effective_date`; corrections count by their own `effective_date`, even
when the gift is outside the period; `giver_count` counts the distinct givers behind both;
rows are ordered by fund name. A statement line is a succeeded gift dated in the year, its
total plus **all** its corrections; a line at or below zero is left out.

**Errors** never carry values (amounts, references, names); a database refusal says only
what was refused.

## 5. The proofs

Each protection was removed in a scratch copy of `giving/` (one textual replacement) and the
named test run; every one failed. Script: `remove_ledger.py` in the session scratchpad.

| Protection removed | Test that then fails |
|---|---|
| `check_gift_move` in `move_gift` | `test_every_illegal_move_is_refused_by_the_ledger_before_the_database` |
| table entry processing to cancelled flipped to allowed | `test_the_table_is_exactly_the_contract` |
| reason check in `move_gift` | `test_a_reason_must_explain_the_move` |
| resolver/person reasons only from unknown | `test_the_resolver_and_a_person_settle_only_unknown_gifts` |
| success needs its payment | `test_a_gift_succeeds_only_with_its_payment` |
| no payment on unknown or cancelled | `test_a_gift_succeeds_only_with_its_payment` |
| effective date in the church's zone (UTC instead) | `test_a_card_gift_succeeds_with_how_it_was_paid_dated_in_the_church_zone` |
| bank gifts keep no card funding or brand | `test_a_bank_gift_counts_on_the_day_it_began_and_keeps_no_card_details` |
| event attempt must be the gift's (code check) | `test_an_event_names_only_an_attempt_of_its_own_gift` |
| a gift set up for one method paid by another | `test_a_gift_set_up_for_one_method_cannot_be_paid_by_another` |
| second payment while in flight | `test_a_second_payment_for_a_gift_in_flight_is_refused` |
| method of a charge in flight (code check) | `test_the_method_of_a_charge_in_flight_never_changes` |
| archived fund takes no unscheduled gift | `test_a_gift_needs_a_fund_of_this_church_and_an_open_one_unless_scheduled` |
| savepoint around refusable writes | `test_a_gift_of_an_unknown_giver_or_account_is_not_found` |
| exactly one church (`church_of`) | `test_the_ledger_refuses_to_run_outside_a_churchs_transaction` |
| only `move_gift` sets status (a status update added elsewhere) | `test_only_move_gift_changes_a_gifts_status` |
| next try only on a failed gift | `test_only_a_failed_gift_has_a_next_try_and_moving_on_clears_it` |
| open-attempt check in `start_attempt` | `test_a_second_attempt_waits_until_the_first_is_finished` |
| gift row lock before an attempt | `test_two_workers_starting_one_gift_make_exactly_one_attempt` |
| gift status check in `start_attempt` | `test_a_gift_that_cannot_take_money_takes_no_attempt` |
| attempt transition check | `test_an_attempt_finishes_with_its_outcome_and_the_same_outcome_again_changes_nothing` |
| same outcome with another failure code | `test_a_failure_recorded_again_with_another_code_is_refused` |
| only a checkout attempt expires | `test_only_a_checkout_attempt_expires` |
| leaving unknown clears the resolver's fields | `test_an_unknown_attempt_stays_open_and_leaves_unknown_cleanly` |
| `needs_person` stays set | `test_checks_of_unknown_attempts_are_counted_and_a_person_once_needed_stays_needed` |
| flagged attempts without a timer are not due | `test_unknown_attempts_come_due_oldest_first` |
| adjustment sign and zero (code check) | `test_each_kind_has_its_sign_and_is_never_zero` |
| only a succeeded gift is corrected (code check) | `test_only_a_succeeded_gift_is_corrected` (6 cases) |
| never larger than the gift (code check) | `test_a_correction_is_never_larger_than_the_gift` |
| same reference recorded differently | `test_a_repeated_correction_is_recorded_once_and_a_different_one_is_refused` |
| unmatched payment decided once | `test_an_unmatched_payment_is_recorded_once_and_decided_once` |
| authorization sealed for its own purpose | `test_the_wording_is_kept_sealed_with_its_hash_and_key_version` |
| authorization text checked against its hash | `test_text_that_does_not_match_its_hash_is_refused` |
| schedule must be the giver's | `test_an_authorization_is_for_a_schedule_of_the_same_giver` |
| no method on a revoked authorization | `test_a_permission_is_revoked_once_and_then_takes_no_method` |
| revoked once (repeat changes nothing) | `test_a_permission_is_revoked_once_and_then_takes_no_method` |
| totals: end of period exclusive | `test_totals_count_succeeded_gifts_and_corrections_by_their_own_dates` |
| totals: distinct givers | same |
| statement leaves out wholly corrected gifts | `test_a_statement_lists_the_givers_gifts_of_the_year_after_corrections` |
| naive times refused | `test_naive_times_are_refused` |

Where the database enforces the same rule, the test also asserts the refusal came from the
ledger (`__cause__ is None`), so removing only the code check fails it; the database half
is proved separately (`test_every_illegal_move_is_refused_by_the_database_too`,
`test_a_finished_attempt_is_refused_by_the_database_too`,
`test_an_adjustment_cannot_be_changed_or_removed`, and Phase 0's tests).

One check is **not separately provable**: the `status = 'succeeded'` filter in the totals
query. `effective_date` is set only when a gift succeeds and succeeded is final, so removing
the filter changes no result; it stays as defence in depth.

## 6. Check results

`bash scripts/check.sh` (its own fresh PostgreSQL 16 cluster, Python 3.13.18):

```
== ruff check                     All checks passed!
== ruff format --check            155 files already formatted
== mypy --strict src              Success: no issues found in 51 source files
== bandit -q -r src               (no output)
== pip-audit                      No known vulnerabilities found
== pytest --cov --cov-branch      1021 passed in 28.46s
                                  TOTAL 2473 statements, 0 missed, 446 branches, 0 partial: 100%
== core/ and db/ alone            TOTAL 351 statements, 0 missed, 84 branches, 0 partial: 100%
All checks passed.
```

The ledger alone: 426 statements, 128 branches, 100% line and branch, from the ledger's own
204 tests (`pytest tests/unit/ledger tests/integration/ledger tests/property/ledger
tests/tenancy/ledger`). No `pragma: no cover`, no `noqa` in the package, no new dependency.

Note for whoever runs the check against a long-lived cluster (`GIVING_TEST_DATABASE_URL`):
`db/bootstrap.py` line 38 (`create role`) is then not reached because the roles already
exist, and coverage reads 99.93%. A fresh cluster gives 100%.

The property test runs 200 examples locally (about 9 s); under the CI profile (2000) expect
about 90 s.

## 7. For the integrator

```python
from giving.ledger import Ledger
from giving.vault import seal, open_sealed  # P02's SealFunction and OpenFunction

ledger = Ledger(seal=seal, open_sealed=open_sealed)
```

- One `Ledger` per process; it holds no state but the two functions.
- Call every method inside `tenant_tx(pool, tenant_id)`; outside one (no church, or a
  `service_tx`) the ledger raises `DatabaseError` before writing.
- Pass `zone = tenant_settings.time_zone` to `move_gift` and `record_adjustment`; pass every
  time from the `Clock`, timezone-aware.
- The ledger commits nothing; a `Conflict`/`NotFound`/`InvalidInput` from it leaves the
  caller's transaction usable (each refusable write is in a savepoint).
- Nothing must be true at start-up beyond migration 0001 being applied.

## Notes on how this session ran

- The worktree was created from an old commit without `giving/`; the branch (which had no
  commits of its own and a clean tree) was moved to `77ed73f` before work began. The
  coordinator confirmed the same.
- The session scratchpad is shared between builders. Early on this session wrote a
  `remove.py` and a `work/` folder at the top of it, apparently where another builder kept
  its own removal script; after noticing, everything moved to `p03-ledger-a4c4/`. Nothing
  outside this worktree's `giving/` was changed otherwise.
