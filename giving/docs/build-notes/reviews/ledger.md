# Review: P03 Ledger (`giving/src/giving/ledger/`)

Reviewer: adversarial review session, 2026-12-05, merged tree `claude/inspiring-gates-79ar6p`
(`f164f9d`). Hand-back read: `giving/docs/build-notes/ledger.md`. Experiments ran in a scratch copy
against a throwaway PostgreSQL 16 on port 55403. The probe tests are in the session scratchpad,
`review-ledger/tools/test_review_probe.py`. The removal script is `review-ledger/tools/mutate.py`.

Baseline: the ledger's own 204 tests pass. Coverage is 100% line and branch (426 statements, 128
branches), confirmed.

## Findings

| ID | Sev | What | Evidence | Fix |
|---|---|---|---|---|
| H1 | HIGH | **Wrong date for a card gift whose news arrives late.** `effective_date` for a card uses `at`, which is when *we* handled the event, not when the processor took the money. A charge at 23:58 on 31 Dec (church time) handled at 00:05 on 1 Jan is dated in the **next tax year**. Catch-up after an outage (`list_events_since`) makes this hours or days. The contract has the same fault (`move_gift` docstring: `succeeded_at = at`). `PaymentFacts` has no time of success. | `api.py:239-244`. Demonstrated: `test_p5_late_webhook_moves_card_gift_into_next_year` passes (`effective_date.year == 2027` for a charge made 2026-12-31 23:58 America/New_York). P07 passes `at=ctx.now` (`webhooks/apply.py:302-309`). | Add `succeeded_at` (the processor's time) to `PaymentFacts`. Use it in `effective_date_for` and for `gifts.succeeded_at`. Until then, P07 and P06 must pass the processor's time of success as `at`. |
| M1 | MEDIUM | **A different payment is accepted silently when the status stays the same.** `move_gift` returns early when the gift already has the target status (`api.py:230-231`), before `_paid_by` checks the payment. A gift `succeeded` with `pi_A`, sent `succeeded` with `pi_B`, comes back unchanged with no `Conflict`, and `pi_B` is not recorded. The same happens for `processing` to `processing`. The hand-back's claim "a gift `processing` with one payment refuses a different payment (`Conflict`)" holds only when the gift leaves `processing`. | Demonstrated: `test_p1_…succeeded…` and `test_p2_…processing…` pass. Today P07 stops the `succeeded` case first (`gift_by_payment_ref` returns none, then `_cannot_take` gives `DUPLICATE_PAYMENT`, `webhooks/apply.py:193-207, 239-248`). The `processing` case is IGNORED by P07 until the second payment succeeds. | In the same-status branch, if `payment` is given and `gift.payment_ref not in {None, payment.payment_ref}`, raise `Conflict`. |
| M2 | MEDIUM | **A second attempt can start after the first one took the money.** `start_attempt` checks only the gift's status and that no attempt is open. An attempt finished `succeeded`, with the gift not yet moved (a crash or bug between two transactions), lets attempt 2 start, which means a new idempotency key and a second charge. Today this is safe only because P06 and P07 commit `finish_attempt` and `move_gift` together. | Demonstrated: `test_p3_new_attempt_after_a_succeeded_attempt` passes (`attempt_no == 2`). `api.py:298-301`. | Refuse `start_attempt` while any attempt of the gift is `succeeded` (or carries a `payment_ref` and is not `failed`/`not_sent`/`expired`). Add the same rule to the `gift_attempts_guard` insert branch. |
| M3 | MEDIUM | **Gift moves are not tied to the state of their attempts.** (a) A gift moves to `succeeded` while its attempt is still `started`. (b) `succeeded` is accepted with `attempt_id` of a `failed` attempt. (c) `person_decided` from `unknown` to `cancelled` or `failed` leaves the attempt `unknown`. It stays in `unknown_attempts_due` for ever and blocks every retry (the open attempt). If the resolver then finds the payment, `resolver_found_payment` is refused from `failed`, because `REASON_SOURCES` allows only `unknown`. | Demonstrated: `test_p10`, `test_p11` and `test_p9` pass. `api.py:247-250` checks only that the attempt belongs to the gift. `machine.py:122-126`. No caller of `PERSON_DECIDED` exists yet. | `move_gift` with `attempt_id` checks the attempt's outcome agrees with `to`. Give the ledger one "a person decided" operation that finishes the open attempt and moves the gift in one call. |
| M4 | MEDIUM | **`set_checkout_ref` overwrites a live checkout.** On a `pending` gift with an open checkout attempt, naming a second checkout replaces `gifts.checkout_ref`. The attempt keeps the old one, because of the `checkout_ref is null` filter. `gift_by_checkout_ref(old)` then returns `None`, so a giver who pays on the first page (two tabs) is not found by checkout reference. | Demonstrated: `test_p4_checkout_ref_overwritten_attempt_keeps_old` passes. `api.py:184-194`, `repository.py:122-126`. | Refuse a different `checkout_ref` while the gift has an open checkout attempt that already names one. Simplest: drop the `checkout_ref is null` filter so the database guard refuses it, and translate that refusal to `Conflict`. |
| M5 | MEDIUM | **Two concurrent corrections with the same reference but different amounts give no `Conflict`.** Both workers pass the `ADJUSTMENT_BY_REF` pre-check. The loser's `on conflict do nothing` returns no row and the method returns `None` ("already recorded"), although its amount differed. | Demonstrated: `test_p7_concurrent_adjustment_different_amount_returns_none` (two threads, −100 and −4000, same `re_` reference): exactly one `None`, no exception. `api.py:420-435`. | When the insert returns no row, re-read `ADJUSTMENT_BY_REF` and raise `Conflict` if the gift or amount differs. |
| M6 | MEDIUM | **No limit on corrections across one gift.** Three full refunds of a 5000-cent gift are all accepted, and `net_cents = −10000`. `statement_lines` then silently leaves the gift out (`amount > 0`), so the over-correction shows up only in totals. This was deliberately deferred to P08 (`phase0-fixes` H3, L11). | Demonstrated: `test_p12_adjustments_sum_beyond_gift` passes. | P08's self-check must flag any gift where the corrections add up to more than the gift. Consider refusing in the ledger when the sum of refund, dispute and return amounts, minus reversals, would pass `total_cents`, under the gift's row lock. |
| M7 | MEDIUM | **Success is recorded without checking how much was taken.** `PaymentFacts` has no amount, so `move_gift(succeeded)` cannot check that the processor took `total_cents`. The check lives in callers: P06's resolver checks it, and P07 checks it only for a gift found through the payment's own reference, not one found by `payment_ref` (`webhooks/apply.py:193-207`). | Suspected, from reading the contract and `api.py:234-244`. | Add `amount_cents` to `PaymentFacts`. Refuse with `Conflict` when it differs from `total_cents`, so the caller records an unmatched payment. |
| L1 | LOW | `move_gift`'s own row lock is proved by no test (removal R16: all 204 tests pass). Two concurrent moves are still kept apart by the `gift_events_chain` trigger's lock and its `from_status` check, but the losing mover gets a `Conflict` instead of being handled correctly. | Removal R16. | Add a two-thread `move_gift` test that asserts both callers end in the right state. |
| L2 | LOW | `set_checkout_ref`'s row lock (R31) and the `checkout_ref is null` filter (R29) are proved by no test. | Removals R29, R31. | Tests, or the fix in M4. |
| L3 | LOW | The code check "a recurring authorization needs a schedule" is proved by no test (R20). The database CHECK raises the same `InvalidInput`, and the test does not assert `__cause__ is None`. | Removal R20. `api.py:506-507`. | Assert `__cause__ is None` in `test_bad_authorizations_are_refused`. |
| L4 | LOW | The `status = 'succeeded'` filter in `TOTALS_BY_FUND` cannot be proved (R9), as the hand-back admits. | Removal R9. | None needed. |
| L5 | LOW | `church_of` refuses a `service_tx` only when two or more churches exist. With exactly one church (the first tenant's real deployment), `select id from tenants` returns that church in a `service_tx`. The write is then refused only by row-level security, as an untranslated psycopg `InsufficientPrivilege`, not the promised `DatabaseError`. Not a leak: reads return nothing. | Suspected from `_db.py:24-37` and the policy `read_own_or_service` (migration line 1806). The test database held 7 churches, so this was not reproduced. | Also require `current_setting('app.scope', true) = 'tenant'`, or call `app_is_service()` and refuse when it is true. |
| L6 | LOW | Hand-back error: "40 cases" each for illegal moves refused by the ledger and by the database. There are **19** each (42 moves to another status, minus 23 allowed). | `pytest --collect-only` counts 19 and 19. | Correct the note. |
| L7 | LOW | The property test proves less than its name says. `totals_from_events` reads `gifts.effective_date` and `total_cents`; events supply only the final status, which the database already forces to match. Only card payments, only fresh references. The database half of the illegal-move test accepts any `RaiseException`. | `tests/property/ledger/test_ledger_totals_property.py:48-58`, `test_ledger_gifts.py:450-464`. | Rebuild the totals from `gift_events` alone (each succeeded event's gift amount and the event's local date). Include bank payments. Match the exception message. |
| L8 | LOW | Statements and totals disagree on the date of a correction. `statement_lines` subtracts every correction whatever its date. `totals_by_fund` counts each correction on its own date. A refund in 2027 lowers the 2026 statement but not the 2026 totals. | `repository.py:274-304`. | Pick one rule with P11 and P08 and write it in the contract. |
| L9 | LOW | `unknown_attempts_due` and `list_funds` have no row limit. | `repository.py:195-202, 47-53`. | Add a limit to `unknown_attempts_due`. |

**Checked and not a finding.** Exception chains (`raise … from exc`) do not carry values. psycopg's
`DETAIL` for a unique violation is withheld from `giving_app`: the cause read only `duplicate key …
"gifts_tenant_id_payment_ref_key"`. That was `test_p6`, which failed as hoped.

## Specification (BUILD.md P03), item by item

| Must do / test | Verdict | Where |
|---|---|---|
| Funds | Done | `api.py:88-116` |
| Gifts; attempts; events; adjustments | Done, with M1 to M5 | `api.py` |
| Status machine, every legal and illegal move written out as a table | Done (49 pairs) | `machine.py:36-86` |
| Every status change through one function that writes the event in the same transaction | Done; a source scan checks it; no other package writes ledger tables (grep of `src/`) | `api.py:211-278`; `test_only_move_gift_changes_a_gifts_status` |
| Totals by fund and period | Done; date rule for corrections differs from statements (L8) | `repository.py:274-293` |
| 100% coverage | Done (confirmed) | |
| Every illegal move refused by code **and** by the database | Done, 19 + 19 cases (not 40, L6) | `test_ledger_gifts.py:416-464` |
| Property: any legal sequence leaves totals equal to the sum of events | Partly: weaker than stated (L7) | property test |
| Adjustments never alter a gift row | Done (examples and Hypothesis) | `test_ledger_adjustments.py:61-200` |

## Removal experiments

Each protection was removed by one textual change in the scratch copy. The whole ledger suite (204
tests) was then run.

| # | Protection removed | Result |
|---|---|---|
| R1 | `_lock_gift` FOR UPDATE everywhere | Failed: `test_two_workers_starting_one_gift_make_exactly_one_attempt` only |
| R2 | same-status early return in `move_gift` | Failed: `test_moving_to_the_status_it_has_changes_nothing` |
| R3 | correction repeated differently gives `Conflict` | Failed: `test_a_repeated_correction_…` |
| R4 | `church_of` exactly one (accept the first of many) | Failed: `test_the_ledger_refuses_to_run_outside_a_churchs_transaction` |
| R5 | `payment_created_at` must be aware | Failed: `test_naive_times_are_refused` |
| R6 | revoke not before accepted | Failed: `test_a_permission_is_revoked_once_…` |
| R7 | an attempt's payment never changes (code) | Failed: `test_an_attempt_finishes_with_its_outcome_…` |
| R8 | totals: corrections filtered by period | Failed: `test_totals_count_succeeded_gifts_…` |
| **R9** | totals: `status = 'succeeded'` filter | **PASSED (204/204)** |
| R10 | `record_unknown_check` only on unknown | Failed: `test_checks_of_unknown_attempts_…` |
| R11 | `needs_person` stays set | Failed: same |
| R12 | `set_checkout_ref` refused on a final gift | Failed: `test_a_checkout_names_the_gift_…` |
| R13 | keyset cursor `<` changed to `<=` | Failed: `test_a_givers_gifts_come_page_by_page_newest_first` |
| R14 | event's attempt must be of this gift (code) | Failed: `test_an_event_names_only_an_attempt_of_its_own_gift` |
| R15 | open-attempt check in `start_attempt` (code) | Failed: `test_a_second_attempt_waits_until_the_first_is_finished` |
| **R16** | `move_gift`'s own row lock (plain read instead) | **PASSED (204/204)** |
| R17 | statement subtracts corrections | Failed: `test_a_statement_lists_the_givers_gifts_…` |
| **R20** | recurring authorization needs a schedule (code) | **PASSED (204/204)**: the database CHECK raises the same type |
| R23 | giver exists before sealing | Failed: `test_bad_authorizations_are_refused` |
| **R29** | attempt `checkout_ref` set only when null | **PASSED (204/204)** |
| R30 | keep the attempt's payment ref when the outcome has none | Failed: `test_an_unknown_attempt_stays_open_…` |
| **R31** | `set_checkout_ref` row lock | **PASSED (204/204)** |
| R32 | SHA-256 over the plaintext (not the sealed bytes) | Failed: `test_the_wording_is_kept_sealed_…` |

## For the integrator

**The ledger needs from others:**

- Build `Ledger(seal=giving.vault.seal, open_sealed=giving.vault.open_sealed)`. The reviewer ran
  `record_authorization` and `authorization_text` with the real P02 functions and a
  `LocalKeyVault` after `ensure_church_keys`, and the round trip passed. The church must have keys
  (`ensure_church_keys`) before the first authorization.
- Call every method inside `tenant_tx`. Never inside `service_tx`: L5 means the guard fails when
  only one church exists.
- `zone` is `tenant_settings.time_zone`. Until H1 is fixed, `at` on a move to `succeeded` must be
  the processor's time of success, not the time we handled it.
- P07 and P06 must keep committing `finish_attempt` and `move_gift` in **one** transaction (M2).
  They must keep checking the amount (M7) and refusing a second payment before calling `move_gift`
  (M1). P07's `_cannot_take` currently does this for `succeeded` only.
- P08's self-check must find gifts whose corrections add up to more than the gift (M6), and
  corrections recorded against a different amount (M5).
- Whoever builds the operator's "decide an unknown gift" command must also finish the open attempt
  (M3). The ledger has no operation for it.
- P05 runs `start_attempt` and `create_checkout` in the same uncommitted transaction
  (`checkout/service.py:474-494`). The attempt row is therefore not durable before the processor
  is asked. The ledger cannot fix this; P05 must decide whether that is acceptable for a hosted
  page.

**Others need from the ledger:**

- Contract changes: `PaymentFacts.succeeded_at` (H1) and `PaymentFacts.amount_cents` (M7).
- A `current_tenant(conn)` helper in `db/` (the hand-back's contract problem 1), with a scope
  check (L5).
- Every package outside the ledger is tested against a fake ledger (`FakeLedger`, `DbLedger`). The
  first run of the real `Ledger` with its callers will be in integration. The behaviours in
  hand-back section 4 (same-status returns, `Conflict` cases, "due" rules) must be checked against
  those fakes.

## What held up

- The status machine table equals the contract pair for pair. Every illegal move is refused by
  code and by the database (19 + 19).
- Gift and event are always written together inside a savepoint. The database's commit-time check
  that a gift's status equals its last event was forced in the property test and passed.
- At most one open attempt, under concurrency: the gift row lock plus the unique index, with a
  two-thread test.
- Idempotency keys are derived from the attempt row. The attempt amount is taken from the gift and
  checked by the database.
- Separation: every query relies on row-level security. Inserts take the church from
  `church_of`, never from the caller. Twelve calls on another church's rows give `NotFound`.
- Error messages carry no amounts, references or names. psycopg's detail is withheld from
  `giving_app`.
- No SQL is built by string formatting. Every time is a parameter. Naive times are refused.
  Cursors are validated. Page size is at most 200.
- Authorization text is sealed with its purpose and church, hashed before sealing, and checked
  against the hash when read.
- 100% line and branch coverage, confirmed.
