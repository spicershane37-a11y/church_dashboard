# Fix phase: P04 providers, hand-back

Builder: the P04 fix session, 2026-12-05, in its own worktree (branch
`worktree-agent-ae81772e5d2e04bef`, started from `9433a1f`). Inputs: `fix-phase-brief-per-package.md`
(P04 section), `DECISIONS-AFTER-REVIEW.md` (items 29 to 33 above all), `reviews/providers.md`,
`fix-foundations.md`, `docs/dev/package-contracts.md`, `docs/dev/verify-with-stripe.md`,
`contract-gaps.md`, ENGINEERING-STANDARDS 3.3. Only `src/giving/providers/` and
`tests/{unit,integration}/providers/` were changed (plus this note). Nothing was pushed or merged.

## Commits

| Commit | What |
|---|---|
| `e54eb0c` | events with no object id are `other`; one odd event never fails a list page; size before HMAC; R2 |
| `673b990` | the probe tries every money route; Stripe shapes and calls after review; logger; API version; one door |
| `77d06f6` | FakeProvider behaves like Stripe; `inject`, `emit_objectless_event`, `fail_payout`, `add_reserve`; new scenarios |
| `d0f09ac` | factory and accounts: audit data, `verifier_for_account`, `accounts_to_visit`, late webhook secret, `reprobe`; integration tests on the real neighbours |
| `a7f5a61` | the removals that survived the first proof run, closed |
| (this note) | hand-back |

New test files: `tests/unit/providers/test_providers_stripe_review.py` (StripeProvider fixes),
`tests/unit/providers/test_providers_fake_like_stripe.py` (each `FAKE_BEHAVES_LIKE_STRIPE` clause,
the new scenarios, every `Fault`, the new controls). `tests/integration/providers/
test_providers_accounts.py` was rewritten on `real_stack`: real `LocalKeyVault` with the church's
own data keys, P02's `seal`/`open_sealed`, P10's `AuditWriter`, P01's `Tenancy`, P11's `Outbox`.
The stand-in vault, seal and audit log of Phase 1 are gone.

## 1. The work list

Status: **FIXED** (commit; the test that fails without it) or **NOT FIXED / PARTLY** (why; who).

### Findings (reviews/providers.md)

| Item | Sev | Status | Commit | Test(s) |
|---|---|---|---|---|
| P04-1 bank failure before success read as returned | HIGH | FIXED. Returned only for a bank charge that is `failed`, `paid` and carries the failure balance transaction; otherwise `failed` with the charge's code. Fake `BANK_FAILS_BEFORE_SUCCESS` books the credit and its reversal and sends `charge.failed`, and reads `failed` | 673b990, 77d06f6 | `test_a_debit_failing_before_success_with_a_reversal_is_failed_not_returned`, `test_only_a_paid_failed_bank_charge_with_its_reversal_is_returned`, `test_a_bank_debit_that_fails_before_success_reads_failed_not_returned` |
| P04-2 events with no object id | HIGH | FIXED. `other` with `object_ref` = event id (also for every type we do not follow); a list item we cannot read is `other` if its id, type, mode and time read; Fake `emit_objectless_event` | e54eb0c, 673b990, 77d06f6 | `test_each_event_names_the_object_to_fetch` (balance.available rows), `test_a_listed_event_we_cannot_read_is_other_and_never_fails_its_page`, `test_an_odd_event_in_a_page_is_other_and_the_page_goes_on`, `test_an_event_about_an_object_with_no_id` |
| P04-3 factory audit refused | HIGH | FIXED. Data `provider_account_id`, `processor`, `mode`, `key_version` (of the sealed key), `purpose` (`provider.api_key`); proved with P10's real writer | d0f09ac | `test_a_safe_account_is_probed_activated_and_the_opening_logged_by_the_real_writer` |
| P04-4 probe incomplete | HIGH | FIXED. Every `MoneyRoute` (`probe.ROUTE_PROBES`, 17 harmless requests); a route counts refused only when every request is a 403 whose message states the permission is missing; `refused_routes` filled; the summary flags follow their routes; payments proved by both probes | 673b990 | `test_a_route_is_refused_only_by_a_refusal_that_states_the_permission_is_missing` (68 cases), `test_every_money_route_has_harmless_probes`, `test_the_summary_flags_follow_their_routes`, `test_a_safe_stripe_key_is_activated_and_its_account_id_kept` (real schema) |
| P04-5 names in the `stripe` logs | HIGH | FIXED. `quiet_stripe_logs`: logger at WARNING, `propagate=False`, run when the factory is built and whenever a client is made; refuses to start if `STRIPE_LOG` or `stripe.log` would print bodies | 673b990, a7f5a61 | `test_the_librarys_logger_is_fixed_at_warning_and_kept_to_itself`, `test_the_logs_are_quiet_after_someone_loosened_them`, `test_the_librarys_console_logging_refuses_to_start`, `test_building_the_factory_quiets_the_librarys_logger` |
| P04-6 point-in-time probe | MEDIUM | FIXED in P04: `ProviderAccounts.reprobe`. Still usable: record only. Not usable: account `pending` (before the capabilities are stored, as the database demands), an active church `pending`, `officer_alert` `provider_key_unsafe`. **Who runs it daily and at start-up is P06/I1**; it needs `tenancy` and `enqueue_email` wired (shared problem 2) | d0f09ac | `test_a_reprobe_that_finds_a_key_grown_unsafe_stops_the_church_and_alerts`, `test_a_reprobe_of_a_still_safe_key_changes_nothing_but_the_record`, `test_a_reprobe_of_a_pending_church_leaves_its_status`, `test_only_an_active_account_is_reprobed`, `test_a_reprobe_needs_the_tenancy_and_email_packages` |
| P04-7 same key, other parameters | MEDIUM | FIXED. Fake: `OutcomeUnknown` for a charge (a checkout: `ProviderError`, as StripeProvider reads Stripe's 400) | 77d06f6 | `test_a_replay_with_other_parameters_is_unknown_because_the_first_did_run`, `test_clause_same_key_other_parameters_is_unknown_for_a_charge` |
| P04-8 dispute statuses | MEDIUM | FIXED. Every status of the pinned library mapped (`warning_*` INQUIRY, `warning_closed` WON, `prevented` PREVENTED, `appeal_*` OPEN); an unknown one is unreadable; `funds_withdrawn` from the dispute's balance transactions, else by status; Fake `SUCCEEDS_THEN_INQUIRY` | 673b990, 77d06f6 | `test_every_dispute_status_and_whether_money_moved`, `test_funds_withdrawn_comes_from_the_disputes_balance_transactions`, `test_a_dispute_status_we_do_not_know_is_unreadable`, `test_an_inquiry_takes_no_money_and_closes` |
| P04-9 bank failure code | MEDIUM | FIXED. For a bank debit the charge's `failure_code` first | 673b990 | `test_a_debit_failing_before_success_with_a_reversal_is_failed_not_returned`, `test_a_debit_with_no_charge_code_falls_back_to_the_intents_error` |
| P04-10 lookup window | MEDIUM | FIXED (as the contract now puts it). The caller passes `started_at - LOOKUP_SLACK`; the provider sends exactly that, no tighter; the Fake honours `created_after` | 673b990, 77d06f6 | `test_the_lookup_reaches_back_exactly_as_far_as_asked`, `test_lookup_honours_created_after` |
| P04-11 cursor expiry | MEDIUM | FIXED. A 400/404 on the first page with a cursor is `CursorExpired`, raised by the call itself (the first page is read at once); other failures stay plain; Fake: unknown cursor and `Fault.LIST_EVENTS_CURSOR_EXPIRED` | 673b990, 77d06f6 | `test_a_cursor_stripe_no_longer_keeps_is_expired_at_once`, `test_other_failures_of_the_first_page_are_not_an_expired_cursor`, `test_an_expired_cursor` |
| P04-12 200 not checked | LOW | FIXED. Amount, gift and attempt of a 200 must be ours, else `OutcomeUnknown`; the lookup's read-back must name our attempt, else `cannot_tell` | 673b990 | `test_a_charge_answered_for_another_amount_or_attempt_is_unknown`, `test_a_lookup_whose_payment_reads_back_for_another_attempt_cannot_tell` |
| P04-13 `expires_at=None` replay | LOW | FIXED. Every parameter from the request: with no expiry none is sent (Stripe's default) | 673b990 | `test_a_page_without_an_expiry_sends_none_so_a_replay_is_identical`, `test_a_page_with_an_expiry_sends_it` |
| P04-14 `InvalidInput` escapes the lookup | LOW | FIXED | 673b990 | `test_a_lookup_finding_a_malformed_id_cannot_tell` |
| P04-15 Fake differences | LOW | FIXED. Each clause of `FAKE_BEHAVES_LIKE_STRIPE` has its test; a count test fails if a clause is added without one | 77d06f6 | `test_clause_*` and `test_every_clause_of_the_promise_has_a_test_below` |
| P04-16 probe inside the transaction | LOW | **PARTLY.** The probe now runs before the account's row is locked, and the status is checked again under the lock afterwards. It still runs inside the caller's open `tenant_tx`, because the contract hands `probe_and_activate`/`reprobe` that transaction (shared problem 1) | d0f09ac | `test_the_probe_runs_with_the_account_row_unlocked` |
| P04-17 `tenant_id` filters | LOW | FIXED. Every statement on `provider_accounts` in `accounts.py` and `factory.py` names the church; a source scan proves it (row security makes a behavioural test impossible) | d0f09ac | `test_every_statement_on_provider_accounts_names_the_church`, `test_the_church_scan_catches_a_planted_statement`, `test_activating_leaves_another_churchs_active_account_alone` |
| P04-18 API version | LOW | FIXED. `API_VERSION = "2026-11-18.endive"` passed to every client | 673b990, a7f5a61 | `test_every_request_names_the_pinned_api_version`, `test_the_version_stays_pinned_when_the_library_moves_on` |
| P04-19 money paths | LOW | FIXED. `StripeProvider._send` is its one door and refuses anything but a GET outside checkout sessions, payment intents, customers and a method's detach; a scan proves only the probe and that door send requests and that no module but the probe names a money path | 673b990 | `test_the_stripe_provider_refuses_to_change_anything_elsewhere`, `test_only_the_probe_and_one_door_of_the_stripe_provider_send_requests`, `test_no_module_but_the_probe_names_a_money_moving_path`, `test_the_scan_catches_a_planted_request` |
| P04-20 size first, require currency | LOW | FIXED. Size checked before any hashing (and the now redundant check in `parse_event_body` removed); currency required on PaymentIntent, payment-mode session, refund, dispute, payout and balance transaction | e54eb0c, 673b990 | `test_a_body_too_large_is_refused_before_it_is_hashed`, `test_an_object_without_its_currency_is_refused`, `test_a_payout_line_without_its_currency_is_refused`, `test_a_set_up_page_with_a_currency_must_be_dollars` |

### Gaps and decisions

| Item | Status | Commit | Test(s) |
|---|---|---|---|
| Gap 10: no mandate on a saved method | FIXED. Fake's `PaymentMethodState.mandate_ref` is `None`, like Stripe's; the checkout result carries it; a charge still checks it | 77d06f6 | `test_clause_a_saved_bank_method_carries_no_mandate` |
| Gap 11 / D33: `method_ready`, instant verification | FIXED. Stripe: `payment_method_options[us_bank_account][verification_method]=instant` whenever a bank may be chosen; `method_ready` only for a complete session whose intent is `succeeded`/`processing` (payment) or `succeeded` (set-up); a bank PaymentMethod is `verified` only when it names its Financial Connections account; a blocked one is not usable. Fake: `Fault.BANK_UNVERIFIED` (set-up and payment pages; no money moves); readiness follows the payment | 673b990, 77d06f6, a7f5a61 | `test_a_bank_page_asks_for_instant_verification_only`, `test_a_completed_page_says_whether_its_method_is_ready`, `test_a_methods_state_comes_from_the_method_itself`, `test_an_unverified_bank_on_a_set_up_page_is_not_ready`, `test_an_unverified_bank_on_a_payment_page_takes_no_money`, `test_a_bank_page_whose_debit_fails_later_is_no_longer_ready` |
| Gap 12: `fetch_payment_method`, `ObjectGone` | FIXED. Both providers; every Stripe fetch maps 404 and an unreadable object to `ObjectGone`; the Fake's unknown objects are `ObjectGone`; `Fault.FETCH_GONE`/`FETCH_FAILS` | 673b990, 77d06f6 | `test_an_unknown_payment_method_is_gone`, `test_a_read_that_fails_moves_nothing_and_says_so`, `test_reads_fail_or_find_nothing_when_told`, `test_an_object_it_does_not_have_is_gone` |
| Gap 14: webhook secret later | FIXED. `add_account(webhook_secret=None)`; `set_webhook_secret` once, pending only; `probe_and_activate` refuses (`Conflict`) an account with no secret, before opening anything; a secret set after the account was first opened reaches the cached Fake | d0f09ac | `test_an_account_can_be_added_before_its_webhook_secret_exists`, `test_the_secret_is_set_once_and_only_while_pending`, `test_the_secret_is_sealed_and_then_checks_signatures`, `test_a_bad_secret_or_another_churchs_account_is_refused` |
| Gap 15: success URL | FIXED (nothing to change): passed as given | 673b990 | `test_the_success_url_is_passed_as_given` |
| Gap 21 / D32: `verifier_for_account` | FIXED. `SignatureVerifier`: opens only the webhook secret, builds no client, writes no audit entry; mode from the account | d0f09ac | `test_the_verifier_checks_signatures_without_opening_the_key_or_logging`, `test_the_verifier_follows_the_accounts_mode_and_secret` |
| Gap 33: refund failure, payout reversal, reserve lines | FIXED. Stripe `refund_failure` -> `REFUND_FAILURE`, `payout_reversal` -> `PAYOUT_REVERSAL`, `risk_reserved_funds` -> `RESERVE`; Fake the same (`fail_payout`, `add_reserve`, failed refunds) | 673b990, 77d06f6 | `test_failed_refunds_resent_payouts_and_reserves_are_their_own_lines`, `test_payout_lines_name_their_payment`, `test_a_refund_that_fails_later`, `test_a_failed_payout_comes_back_in_the_next_one`, `test_a_reserve_is_held_and_released` |
| Gap 37: `accounts_to_visit` | FIXED. Active and disabled accounts of the church, oldest first | d0f09ac | `test_every_account_but_a_pending_one_is_visited` |
| Gap 71: Fake controls and scenarios | FIXED. `inject` (every `Fault`, `times`), `emit_objectless_event`, `fail_payout`, `add_reserve`; `BANK_FAILS_BEFORE_SUCCESS`, `SERVER_ERROR`, `SUCCEEDS_THEN_INQUIRY` | 77d06f6 | `test_providers_fake_like_stripe.py`; `test_every_control_added_after_review_is_built_and_exercised` |
| Gap 72: `account_ref` | FIXED. The probe keeps the account id it found (Stripe: `GET /v1/account` or the permission message; Fake: its `account_ref`); stored with `coalesce` | 673b990, d0f09ac | `test_the_probed_account_id_is_stored`, `test_a_safe_stripe_key_is_activated_and_its_account_id_kept`, `test_the_account_named_in_the_refusal_is_kept` |
| D1: `PaymentState.succeeded_at` | FIXED. Stripe: the charge's `created` (the intent's if the charge is not expanded), only when succeeded; Fake: the time it succeeded | 673b990, 77d06f6 | `test_succeeded_at_is_the_charge_time_and_only_when_succeeded`, `test_the_time_the_money_was_taken_is_reported` |
| D29, D30, D31, D32, D33 | FIXED as above (P04-4, P04-5, P04-2, gap 21, gap 11) | | |
| `# VERIFY-WITH-STRIPE:` marks | FIXED. All 24 items of `docs/dev/verify-with-stripe.md` are marked where the code relies on them; a test fails if one is unmarked or a mark names no item | 673b990, 77d06f6 | `test_every_item_to_verify_with_stripe_is_marked_where_the_code_relies_on_it` |

### FIX-PHASE markers

All removed: `fake.py` (controls; `fetch_payment_method`), `probe.py`, `stripe_provider.py`
(`fetch_payment_method`), `accounts.py` (class), `factory.py` (class),
`test_providers_interface.py` (the not-built test, replaced by
`test_every_control_added_after_review_is_built_and_exercised`), `test_providers_probe.py` (three:
a safe key is now usable once every route is probed). `grep -rn "FIX-PHASE(providers)"` finds
nothing.

### Removals that survived the review

- **R2** (duplicate signature header): closed by
  `test_a_valid_signature_sent_twice_under_two_spellings_is_refused` (the old test's copies were
  invalid anyway, so using the first still refused).
- **R12** (returned for any kind): closed by
  `test_only_a_paid_failed_bank_charge_with_its_reversal_is_returned` (card case).
- **R13** (payment ref of an open page): closed by
  `test_an_open_page_reports_no_payment_even_with_an_intent`.
- **R14** (net = gross - fee in the shapes): **redundant, deleted**. `PayoutLine.__post_init__`
  makes the same check and `_read` turns its `InvalidInput` into `ProviderError`;
  `test_a_payout_line_that_does_not_add_up_is_refused_by_the_line_itself` proves the line still
  refused.

## 2. Proofs by removal (R7)

Each protection was removed by one textual change in a scratch copy of the tree
(`/tmp/claude-0/s/782697927357/scratchpad/fix-providers/mut/run.py`), the named tests run, the
file restored. Final run, on `a7f5a61`: **67 of 67 caught**. The first run (on `d0f09ac`) let
four through; each was closed in `a7f5a61`: the API-version pin (the library's default equalled
ours; now proved against a moved default), the factory quieting the logger (every client also
did; now proved alone), the Fake's readiness following its payment (now a bank debit failing
after completion), and the Fake's separate endpoint check (redundant: a charge request never
equals a checkout request; removed).

| Protection removed | Result |
|---|---|
| probe: any 403 counts as refused | caught |
| probe: one refused request refuses the route | caught |
| probe: a route left unprobed (topup) | caught |
| probe: account routes refused without the account | caught |
| probe: account id not kept | caught |
| shapes: returned without proof of success (P04-1) | caught |
| shapes: returned for any kind (R12) | caught |
| shapes: bank code from the intent first (P04-9) | caught |
| shapes: prevented read as open (P04-8) | caught |
| shapes: funds_withdrawn always true | caught |
| shapes: unknown dispute status read as open | caught |
| shapes: currency may be missing (P04-20) | caught |
| shapes: method_ready without the intent's state | caught |
| shapes: every bank account verified (D33) | caught |
| shapes: a blocked bank account usable | caught |
| shapes: payment_ref for an open page (R13) | caught |
| shapes: failed refund read as refund (gap 33) | caught |
| shapes: reserve read as other | caught |
| shapes: succeeded_at missing (D1) | caught |
| events: an object without id refused (P04-2) | caught |
| events: an unreadable listed event fails the page | caught |
| events: other events keep the object id | caught |
| signature: size checked after hashing (P04-20) | caught |
| signature: duplicate header, first used (R2) | caught |
| charge: 200 for another amount trusted (P04-12) | caught |
| checkout: expiry from the clock when none asked (P04-13) | caught |
| checkout: no instant verification (D33) | caught |
| lookup: InvalidInput escapes (P04-14) | caught |
| lookup: read-back attempt not checked | caught |
| events list: expired cursor a plain error (P04-11) | caught |
| fetch: 404 not ObjectGone (gap 12) | caught |
| fetch: unreadable not ObjectGone | caught |
| one door: writes anywhere (P04-19) | caught |
| api version not pinned (P04-18) | caught |
| logger still propagates (D30) | caught |
| logger level not raised (D30) | caught |
| STRIPE_LOG allowed | caught |
| fake: other parameters a known failure (P04-7) | caught |
| fake: a key kept per endpoint (P04-15) | caught |
| fake: a 5xx not stored | caught |
| fake: detaching an unknown method is fine | caught |
| fake: a bank refund succeeds at once | caught |
| fake: a saved method carries its mandate (gap 10) | caught |
| fake: no credit and reversal before success | caught |
| fake: lookup ignores created_after | caught |
| fake: a revoked key does nothing | caught |
| fake: every bank verified | caught |
| fake: unknown objects a plain error | caught |
| fake: unknown cursor a plain error | caught |
| fake: an inquiry takes money | caught |
| fake: method_ready ignores the payment | caught |
| fake: succeeded_at not set | caught |
| fake: failed refund line category | caught |
| factory: old audit data (P04-3) | caught |
| factory: verifier opens the key (D32) | caught |
| factory: pending accounts visited (gap 37) | caught |
| factory: a late secret never reaches the fake | caught |
| factory: stripe logger left alone | caught |
| accounts: probe with the row locked (P04-16) | caught |
| accounts: other church's statement (P04-17) | caught |
| accounts: secret set twice (gap 14) | caught |
| accounts: activation without a secret attempted | caught |
| accounts: reprobe leaves the church active (P04-6) | caught |
| accounts: reprobe sends no alert | caught |
| accounts: reprobe stores before pending | caught |
| accounts: account_ref not stored (gap 72) | caught |
| accounts: an unsafe key activated | caught |

## 3. Shared problems (not edited; who must act)

1. **R5 cannot hold for `probe_and_activate` and `reprobe` with the contract's signature.** Both
   take the caller's `conn`, which is an open `tenant_tx`, so the probe's network calls (about 20
   for Stripe now, 30 s timeout each) still run inside that transaction. P04 probes before
   locking the account's row and re-checks under the lock, which removes the long row lock but
   not the open transaction. Fix: the contracts owner gives these two methods the pool and the
   church id (P04 then opens the key and audits in one transaction, probes with none open, and
   stores in a third), or P01's split `connect_processor` (contract-gaps 14 (c)) and I1's
   daily job call a probe step outside any transaction. **Who:** contracts owner / integrator, P01.
2. **`ProviderAccounts` needs `tenancy` and `enqueue_email` for `reprobe`.** The wiring map
   (`docs/dev/package-contracts.md` "Wiring", contract-gaps section 3) and
   `tests/fixtures/real_stack.py` build `ProviderAccounts(vault=, seal=, factory=)`. Add
   `tenancy=tenancy, enqueue_email=outbox` (the outbox must then be built before the accounts);
   without them `reprobe` raises `ConfigError` (`add_account`, `set_webhook_secret` and
   `probe_and_activate` do not need them). **Who:** integrator (wiring, `real_stack`).
3. **`ready_church`'s officer cannot be emailed by the real outbox.** It is inserted with
   placeholder sealed bytes (`factories.insert_user`), so P11's `Outbox` fails to open the
   address (`SealedValueDoesNotOpen`) for any officer alert in a `real_stack` test. My reprobe
   test reseals a fake identity for that officer first (`officer_with_an_address`). **Who:**
   fixtures owner / P01 (`FIX-PHASE(tenancy)` in `real_stack.py`) or P09 (`invite_user`).
4. **`Tenancy.tenant_by_id`** (a `TenancyApi` member) is not implemented in this tree; my tests
   read `tenants.status` directly instead. **Who:** P01.
5. **`docs/dev/verify-with-stripe.md` needs three additions** (I may not edit it): item 1
   should name the discriminator now used (`charge.paid` true on a return after success, false
   on a failure before success); item 2 should say that `/v1/balance_transfers` is not in the
   pinned library at all, and that Issuing and Treasury routes on an account without those
   products may answer something other than a permission 403, in which case **every Stripe key
   stays pending** until the probe is adjusted from the recorded answers; and a new item for
   `PaymentState.succeeded_at` of a bank debit (Stripe states no time of settling; the charge's
   `created` is used, which only `gifts.succeeded_at` reads, not the gift's date).
6. **CHANGELOG** (`giving/CHANGELOG.md`) has no entry for this work: a shared file. Suggested
   line: "Providers: the key probe tries every money route; events Stripe sends about objects
   without an id no longer break webhooks or catch-up; the test processor behaves like Stripe in
   the cases the reviews found."
7. The contract's `FakeProviderControl.fail_payout` says "a payout already reported paid"; the
   Fake also lets a pending or in-transit payout fail (Stripe can fail those too), and refuses
   one already failed or cancelled.

## 4. What other packages must now know (FakeProvider and StripeProvider behaviour)

- **Same idempotency key, other request** on `charge_saved`: `OutcomeUnknown` (was
  `ProviderError`). A key first used for a checkout and then for a charge (or the reverse) is
  refused the same way (charge: `OutcomeUnknown`; checkout: `ProviderError`).
- **`Scenario.SERVER_ERROR`**: `OutcomeUnknown`, nothing charged, and every replay within 24 h
  gets `OutcomeUnknown` again; the lookup then finds nothing (`NEVER_CONFIRMED` after the window).
- **Unknown objects** in every `fetch_*` are `ObjectGone` (a `ProviderError`, so code catching
  `ProviderError` is unaffected; P07 should treat it as permanent).
- **`detach_payment_method` of a method the Fake never saw** raises `ProviderError` (it used to
  adopt it silently). Tests that detach a factory-made method must make it known first (charge
  it, or save it through a checkout page).
- **`PaymentMethodState.mandate_ref` is always `None`** (Fake and Stripe); take the mandate from
  `CheckoutResult.mandate_ref` (P05, contract-gaps 10). The Fake still refuses a bank charge
  whose mandate is not the method's.
- **`PaymentState.succeeded_at`** is set exactly when succeeded.
- **`CheckoutResult.method_ready`** is false for open and expired pages, for a bank awaiting
  micro-deposits (`Fault.BANK_UNVERIFIED`: on a payment page the session completes but the
  payment is `requires_action` and takes no money), and for a bank page whose debit later failed.
- **Bank refunds** are `pending`, then `succeeded` after `ChargeScript.delay` with a
  `refund.updated` event; card refunds succeed at once.
- **A failed refund's payout line** is `REFUND_FAILURE` (was `REFUND`) in both providers; Stripe
  `payout_reversal` is `PAYOUT_REVERSAL` (was `PAYOUT`); `risk_reserved_funds` is `RESERVE` (P08).
- **`BANK_FAILS_BEFORE_SUCCESS`** puts a `CHARGE` line (+amount, no fee) and a `RETURN` line
  (-amount) for the failed payment into the next payout, as Stripe's pending credit and its
  reversal would be (P08 must explain or acknowledge them).
- **Events**: an event of a type we do not follow, or whose object has no id, is `OTHER` with
  `object_ref` = **the event id** (it used to be the object's id, e.g. `customer.updated`,
  `charge.*` without a payment, `mandate.*` without a method). P07 records it skipped.
- **`list_events_since`** with a cursor the processor does not know raises `CursorExpired`
  (was `ProviderError`); StripeProvider raises it from the call, not while iterating.
- **Disputes**: `INQUIRY` and `PREVENTED` exist; `warning_closed` reads `WON` with
  `funds_withdrawn=False`. Book money only when `funds_withdrawn` (P07, webhooks F10).
- **Accounts**: `add_account` takes `webhook_secret=None`; `probe_and_activate` raises `Conflict`
  for an account without a secret (P01's connect flow must set it first); `reprobe` exists;
  `ProviderAccounts(..., tenancy=, enqueue_email=)`.
- **Factory**: `verifier_for_account` returns a `SignatureVerifier` (no key, no audit);
  `accounts_to_visit`; the key-opened entry has five data keys; building the factory raises
  `ConfigError` if `STRIPE_LOG` is set (I1 must not set it).
- **StripeProvider** no longer sends `expires_at` when the request has none, asks for instant
  bank verification whenever a bank may be chosen, sends `Stripe-Version: 2026-11-18.endive`,
  and refuses any non-GET outside its four paths.
- **The probe** makes 17 route requests plus `GET /v1/account` and the two payment probes; a
  Stripe key is usable only if Stripe answers each route with a permission 403 (see shared
  problem 5 for the risk that none ever is until verified).

## 5. Check results

`bash scripts/check.sh` on `a7f5a61` (code identical to the hand-back commit), against a
fresh throwaway PostgreSQL 16 (port 55504, data under `/tmp/fix-providers-pg`, stopped and
removed at the end): ruff, ruff format, `mypy --strict` (116 files), bandit, pip-audit (no
known vulnerabilities): clean. **3626 tests passed**, 0 failed (3369 at the foundations' hand-back).
Coverage **100% line and branch**
(9677 statements, 2316 branches); `core/` and `db/` alone 100%. `giving.providers` alone: 100%
line and branch from its own tests (`tests/{unit,integration}/providers`,
`tests/integration/test_real_stack.py`). "All checks passed."

An earlier run against a cluster reused from a previous run showed 99% only because
`db/bootstrap.py`'s "create the role" branch is reached only on a cluster where the roles do not
exist yet; on a fresh cluster it is 100%. Nothing to fix; noted so nobody chases it.
