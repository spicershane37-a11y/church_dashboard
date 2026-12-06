# P05 hand-back: Checkout flows (`checkout/`)

> **Fix phase (2026-12-06).** This note describes Phase 1. The fix phase changed the API and
> the flows: `start(tenant_id, ...)` and `expire_abandoned(tenant_id, ...)` open their own
> transactions (the service is built with `pool=`), the money is recorded before the method
> is saved, `complete_from_return` returns a `ReturnOutcome`, the set-up page is stored, and
> the `# CONTRACT GAP:` work-arounds in section 3 are gone. Where this note and
> `fix-checkout.md` differ, `fix-checkout.md` is current, including the wiring in its
> section 6.

Builder: one Claude Opus session, 2026-12-05, branch `worktree-agent-a484f0d1ff94f41ff`,
built on `77ed73f` (the Phase 1 brief). Not pushed; no pull request.

**Base.** The worktree was created from `main` (`c629936`), which has no `giving/` folder.
The branch had no work of its own, so before starting I moved it to `77ed73f` (the
integration branch's tip, where the brief is) with `git reset --hard`. No merge or rebase of
anyone's work; nothing outside the worktree was touched.

## 1. What was built

| File | What it is |
|---|---|
| `src/giving/checkout/__init__.py` | Exports the service, the reads, the rules and the wording. |
| `src/giving/checkout/wording.py` | `render_authorization`: the one source of the repeating-gift wording (DRAFT, from PLAN 4.4), with `WORDING_VERSIONS`; money, dates, ordinals and cadences written without floats or locale. |
| `src/giving/checkout/rules.py` | `plan_gift`: the server-side check of a request (limits, features, method, cadence, start date in the church's zone, name and address); `schedule_anchors`; `CHECKOUT_LIFETIME` (1 h), `SETUP_ABANDONED_AFTER` (4 days). |
| `src/giving/checkout/repository.py` | `PgCheckoutReads`: the only SQL in P05 (reads only) and the per-checkout transaction-level advisory lock. |
| `src/giving/checkout/service.py` | `CheckoutService` (`CheckoutApi`: `start`, `complete_checkout`, `expire_abandoned`) plus `complete_from_return`, `authorization_text`, `cover_fee_offer`; `HttpsReturnUrls`. |
| `tests/unit/checkout/fakes.py` | In-test fakes of P01, P02, P03, P04, P06, P08, P11 written from their contracts, keeping the rules checkout relies on (status machines, one open attempt, set-once fields, de-duplicated email). |
| `tests/unit/checkout/test_checkout_start.py` | 75 cases: order of writes, limits (Hypothesis), switches, features, funds, names, cover-the-fee (Hypothesis), the rate rule, recurring set-up, authorization byte for byte. |
| `tests/unit/checkout/test_checkout_complete.py` | 48 cases: return-then-webhook, webhook-then-return, any order and count (Hypothesis), bank processing then success, failures, unmatched payments, recurring completion, verification, the return page. |
| `tests/unit/checkout/test_checkout_expire.py` | 7 cases: expiry only on the processor's word and after the page's hour; set-up give-up time; re-check under the lock. |
| `tests/unit/checkout/test_checkout_wording.py` | 50 cases: exact wording for bank and card, refusals, cadences, ordinals, cents (Hypothesis), anchors (Hypothesis), return addresses. |
| `tests/integration/checkout/test_checkout_repository.py` | 9 cases against PostgreSQL as `giving_app` in `tenant_tx`: each query, another church's rows unseen, and the lock holding a second transaction off. |

How the flows run:

* **Start** (`start`). `require_giving_enabled` (not `recurring=True`, see 4.3), `plan_gift`,
  an active fund, the covered fee from `fee_rate_for` only, `provider_for`, then
  `find_or_create_by_email`. One-time: `create_gift`, `start_attempt(kind=checkout)`, then
  `create_checkout` with the attempt's key and id, `set_checkout_ref`, `move_gift(pending,
  checkout_opened)`. Repeating (D28): `create_pending_schedule`, `record_authorization`
  (exact text, no method yet, `accepted_at = at`), then either the first gift
  (`due_date = start_date`) and a payment page that saves the method, or a set-up page
  keyed `setup_idempotency_key_for(schedule)`. A page whose address is not `https://` is
  refused. Every page expires after `CHECKOUT_LIFETIME`.
* **Complete** (`complete_checkout`, one path for return and webhook). Locks the checkout's
  reference, reads the gift, and acts only on the processor's `CheckoutResult` and the
  payment fetched with `fetch_payment`. Open: nothing. Expired: attempt `expired`, gift
  `cancelled` (`checkout_expired`), a set-up schedule cancelled. Complete: the payment must
  name this gift and this attempt, the gift must not be cancelled, the amount must equal
  the total, and no other payment may be recorded; otherwise `record_unmatched_payment`
  and one `officer_alert` (`unmatched_payment`), the gift untouched. Then the customer is
  stored, the attempt finished and the gift moved (processing or succeeded; failed for a
  failed or cancelled payment; nothing for `requires_action`), the receipt or failure notice
  queued, and for a schedule the method saved, named on the authorization and, once
  active, `activate_schedule` and `schedule_confirmation`. Each step is skipped when
  already done, so repeats change nothing.
* **Expire** (`expire_abandoned`). For each gift whose checkout attempt is still `started`
  an hour after it began, fetch the page and apply it (so a page paid but never reported
  is completed, not cancelled). Cancel set-up-only schedules with no named method after 4
  days. Activate schedules whose named bank account has become `active`.

## 2. What was not built, and why

* **Rate limiting** (`RateLimiter`, `CHECKOUT_PER_ADDRESS*`): `CheckoutApi.start` has no
  client address, so I1 must call the limiter before `start`. Not done here.
* **A one-time bank authorization** (`one_time_bank`): PLAN 4.4 has no wording for it, and
  the processor's hosted page shows its own bank mandate. Only repeating gifts record one.
* **Giving up on a bank account that never verifies**: a schedule whose bank account stays
  `pending_verification` stays `pending_setup` (harmless: the scheduler ignores it). A
  cut-off needs a decision.
* **Per-row isolation in `expire_abandoned`**: an unexpected error on one row (other than
  `ProviderError` from the fetch, which is skipped) ends the sweep and the caller's
  transaction rolls back; the next sweep starts again. Catching it without a savepoint
  could commit half a row, and the contract gives a connection, not a pool. I1 should run
  the sweep per church and log failures.
* No real `LedgerApi`, `GiversApi` etc. exist here, so there is no end-to-end test through
  the database; I2 should run the flows with the real packages and `FakeProvider`.

## 3. Contract problems

1. **No way to read a saved payment method.** `GiversApi.save_payment_method` needs a
   `PaymentMethodState`, but a completed checkout gives only `payment_method_ref` and
   `PaymentProvider` has no `fetch_payment_method`. Worked around, marked
   `# CONTRACT GAP:` in `service._fetch_payment_method`: it calls `fetch_event_object` with
   a `ProviderEvent` descriptor (`object_kind=payment_method`, `object_ref` = the method,
   `event_id = "giving-checkout-read-<ref>"`) that is never stored. **P04 must make
   `fetch_event_object` fetch by `object_kind`/`object_ref` alone** (Stripe: retrieve the
   PaymentMethod), or better, add `fetch_payment_method(ref)` to the contract.
2. **A set-up checkout's reference is stored nowhere** (no `checkout_ref` on `schedules`).
   So the return page cannot look a set-up up from our rows, and `expire_abandoned` cannot
   ask the processor about it. Handled: the return page accepts the processor's checkout id
   from the address as a lookup key only (the fetched page must name the schedule and be
   set-up mode), and abandoned set-ups are cancelled after 4 days without asking. A
   `schedules.setup_checkout_ref` column (or a `SchedulerApi` setter) would remove both.
3. **No attempt `checkout_ref` setter.** `gift_attempts.checkout_ref` exists but no
   `LedgerApi` call sets it (`set_checkout_ref` is for the gift). Left empty; the gift
   carries the page's reference.
4. **No reason code for "paid for a gift that was cancelled".** Recorded as
   `unknown_reference` (marked `# CONTRACT GAP:`). A `gift_cancelled` `UnmatchedReason`
   would say it plainly.
5. **`start` takes the caller's connection**, so the attempt row is written in the same
   transaction as `create_checkout`, not committed before it (M4 asks for "write down, then
   ask"). If the process dies after the processor made the page but before commit, the page
   names a gift that does not exist: a payment on it reaches `complete_checkout`, which
   raises `NotFound` (P07: "try later") for ever. Money is not lost (the processor holds
   it) but nothing records it. Either I1 commits the attempt first (a two-transaction
   `start`) or P07 records a long-`NotFound` checkout payment as `unknown_reference`.
6. **`GiftRequest` has one date**, so twice-a-month schedules need a rule for the second
   day: P05's `schedule_anchors` (start day and the day 15 from it). See 4.4.
7. **No `LedgerApi` call lists gifts awaiting a checkout, or reads an attempt or a
   schedule**; P05 reads those rows itself (`repository.py`). Allowed by the one-writer rule
   (reading is fine) but the queries depend on the frozen column names.
8. Minor: PLAN 4.4's card draft says "It will not keep trying", while
   `contracts.scheduler.RETRY_RULES` retries soft card declines three times. The wording is
   kept as drafted; the attorney and the church should settle it.

## 4. Assumptions other packages must share

1. **P03 `move_gift` records `payment.payment_ref`** whenever `payment` is given (P05
   passes it for `processing` too, not only `succeeded`), and `finish_attempt` stores
   `outcome.payment_ref`. Duplicate detection reads either.
2. **P03 `move_gift` to the status the gift already has is a no-op** (as documented), and
   `finish_attempt` refuses a move not in `ATTEMPT_TRANSITIONS` (P05 never asks for one).
3. **P07 calls `complete_checkout` for checkout objects** and turns `NotFound` into
   `retry_later`; `InvalidId`/`InvalidInput` (not our reference) into `ignored`. Later
   payment events (bank `processing` to `succeeded`) are P07's, through the ledger; P05's
   completion also advances them if called again.
4. **Twice-a-month anchors**: `day_1` = start day and `day_2` = start day + 15 when the
   start is on or before the 16th, else (start day - 15, start day). P06's `DueDates`
   works from the stored anchors, so it needs nothing more.
5. **The authorization is recorded at `start`** (when the giver presses Start My Gift),
   with `payment_method_id = NULL`, and the method is named once at completion
   (`attach_authorization_method`). P06's `cancel_schedule` revokes it for an abandoned
   checkout (`schedule_cancelled`), as its contract says.
6. **A repeating gift's method is chosen on our page first** (`method_kind` required for a
   repeating gift), because the bank and card wordings differ and the authorization is
   recorded before the hosted page. I1's form must ask for it.
7. **`require_giving_enabled(recurring=False)` for every new checkout**, repeating ones
   too: `recurring=True` is for the scheduler and the resolver (its docstring). A church
   with recurring paused can still set up a new schedule; its gifts wait for the switch.
8. **The covered fee for a repeating gift** is worked out once at set-up and fixed on the
   schedule (`NewSchedule.fee_cover_cents`, `fee_rate`), as M11 says; P06 copies it to
   every due gift.
9. **P11 templates**: `schedule_confirmation` is queued only when the schedule becomes
   active; the authorization copy comes from `LedgerApi.authorization_text`.
10. The wording says "the bank account (card) I choose on the next page" instead of the
    bank, brand and last four in PLAN 4.4: those are known only after the hosted page, and
    the text must be what was shown before it. The confirmation email names the method.

## 5. Proofs: each protection, its test, and the test failing without it

Script: `remove.py` in the session scratchpad (copy `giving/`, make one exact textual change,
run the named test; it must fail). All 41 removals made their test fail.

| Protection removed | Test that then fails |
|---|---|
| limits check in `plan_gift` | `test_amounts_outside_the_churchs_limits_are_refused_before_anything_is_written` |
| `require_giving_enabled` (replaced by `get_settings`) | `test_the_off_switches_stop_a_gift_before_anything_is_written` |
| attempt row before `create_checkout` | `test_the_attempt_row_exists_before_the_processor_is_asked` |
| page keyed by the attempt's idempotency key | `test_a_one_time_gift_is_written_then_sent_to_the_hosted_page` |
| one method on a covering page | `test_covering_the_fee_adds_the_plans_amounts_and_offers_one_method` |
| rate only from `fee_rate_for` | `test_the_nonprofit_card_rate_is_used_only_once_verified` |
| authorization stored as rendered (`.strip()` added) | `test_the_authorization_stored_equals_the_text_rendered_byte_for_byte` |
| second payment for a paid gift is unmatched | `test_a_second_payment_for_a_paid_gift_is_unmatched_and_alerted` |
| finished attempt not moved again | `test_return_then_webhook_gives_one_gift` |
| completion takes the checkout lock | `test_both_completions_wait_on_the_checkouts_lock_before_reading` |
| the lock is a real database lock | `test_one_checkout_is_completed_by_one_transaction_at_a_time` (DB) |
| amount equals the gift's total | `test_a_payment_that_does_not_fit_the_gift_never_changes_it` |
| payment names the gift | same |
| payment names the gift's attempt | same |
| a cancelled gift takes no payment | `test_a_payment_for_a_cancelled_gift_is_unmatched` |
| a payment from another page is not the gift's | `test_a_payment_from_another_page_for_the_same_gift_is_unmatched` |
| expiry only on the processor's word | `test_a_page_found_paid_is_completed_not_cancelled` |
| pages asked about only after their hour | `test_an_abandoned_checkout_is_cancelled_once_the_processor_says_expired` |
| set-ups given up only after 4 days | `test_an_abandoned_set_up_is_cancelled_only_after_the_waiting_time` |
| re-check under the lock before cancelling a set-up | `test_a_set_up_completed_in_the_meantime_is_not_cancelled` |
| return page: fetched page must name the gift | `test_the_return_page_refuses_a_page_that_names_another_gift` |
| return page: fetched set-up must name the schedule | `test_the_return_page_refuses_a_set_up_page_of_another_schedule` |
| only `https://` processor pages | `test_a_page_that_is_not_https_is_never_used` |
| return addresses are https | `test_bad_public_addresses_are_refused` |
| a giver who is not active cannot give | `test_a_giver_who_is_not_active_cannot_start_a_gift` |
| only active funds | `test_an_unknown_or_archived_fund_is_refused` |
| features: one-time off; methods; cover-the-fee off | `test_features_the_church_has_switched_off_are_refused` (3 removals) |
| features: repeating gifts and cadences | `test_repeating_gifts_the_church_does_not_offer_are_refused` |
| repeating gift needs its method first | `test_a_repeating_gift_needs_its_method_chosen_first` |
| no start in the past | `test_a_repeating_gift_starts_between_today_and_a_year_ahead` |
| "today" in the church's zone (replaced by UTC date) | `test_today_is_the_churchs_today_not_utcs` |
| names are one line | `test_names_and_addresses_are_checked` |
| wording refuses multi-line terms | `test_terms_that_could_mislead_are_refused` |
| activate only with an active method | `test_a_bank_account_awaiting_verification_activates_once_verified` |
| method kind must be the schedule's | `test_a_method_of_the_wrong_kind_never_activates_a_schedule` |
| never re-point an authorization's method | `test_an_authorization_already_naming_another_method_is_not_changed` |
| SQL: open checkouts need a `started` attempt | `test_open_checkouts_are_found_only_once_their_hour_is_up` (DB) |
| SQL: a set-up whose method is named is not abandoned | `test_abandoned_set_ups` (DB) |
| SQL: ready only when the method is `active` | `test_schedules_ready_once_their_method_is_usable` (DB) |

The "only active funds" check first survived its removal (the fake ledger already hides
archived funds); the test now also feeds checkout a list with an archived fund, and fails
without the check.

## 6. Check results

`bash scripts/check.sh` (local PostgreSQL 16 cluster, Python 3.13.18), at the end:

```
== ruff check                     All checks passed!
== ruff format --check            150 files already formatted
== mypy --strict src              Success: no issues found in 51 source files
== bandit -q -r src               (no output)
== pip-audit                      No known vulnerabilities found
== pytest --cov --cov-branch      996 passed (777 before P05; 189 checkout tests,
                                  30 more from the existing scans of the new files)
                                  TOTAL 2615 statements, 0 missed, 514 branches, 0 partial: 100%
== core/ and db/ alone            TOTAL 351 statements, 0 missed, 84 branches, 0 partial: 100%
All checks passed.
```

`checkout/` alone: 568 statements, 196 branches, 100% line and branch (unit and
integration tests together; the repository is covered by the database tests). No
`# pragma: no cover`. No new dependency.

## 7. For the integrator

```python
from giving.checkout import CheckoutService, HttpsReturnUrls, PgCheckoutReads

checkout = CheckoutService(
    tenancy=tenancy_api,
    givers=givers_api,
    ledger=ledger_api,
    scheduler=scheduler_api,
    reconcile=reconcile_api,
    providers=provider_factory,
    enqueue_email=notify.enqueue_email,
    vault=vault,
    return_urls=HttpsReturnUrls(config.public_base_url),
    reads=PgCheckoutReads(),
)
```

* Every call takes the church's `tenant_tx` connection and an `at` from the `Clock`.
* `HttpsReturnUrls` needs an `https://` base with no trailing slash; it makes
  `/c/<slug>/give/return/<reference>` and `/c/<slug>/give/cancelled/<reference>`. I1
  serves both. The return page calls `complete_from_return(tenant_id, reference=...,
  checkout_ref=..., at=...)` (changed by I1-web for R5: it takes the church id and opens its
  own transactions, none open while the processor is asked; `build-notes/i1-web.md`
  section 4). `checkout_ref` from the address is a hint only and is never trusted: the page
  completed is the one stored with the gift or schedule. Show "thank you" only for the
  returned `ReturnOutcome.COMPLETED`, never from the address. A completed page whose payment
  reads `failed` is canceled at the processor (no transaction open) before its attempt may be
  closed as failed; a cancel that is not confirmed holds the attempt (join note,
  `build-notes/join-web-ops.md` item 3).
* Before `start`: I1 calls the `RateLimiter` (`checkout_per_address`, and the global one in a
  `service_tx`), shows `authorization_text(conn, request, at=...)` in the authorization box
  for a repeating gift (escaped) and `cover_fee_offer(...)` in the cover-the-fee box. Call
  `start` with the same request in the same day so the stored wording equals the shown one.
* P07 calls `complete_checkout` with the fetched checkout object.
* A job runs `expire_abandoned(conn, at=...)` per church at least hourly (the page lives an
  hour); it opens the church's key per account through the factory (audited by P04).
* The single-gift limits are `Limits` (before any covered fee); a covered fee is never
  more than the gift.
