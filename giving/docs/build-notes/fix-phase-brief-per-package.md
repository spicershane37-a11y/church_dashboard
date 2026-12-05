# Fix phase: the work list for each package

Written 2026-12-06 by the shared-foundations builder, after `DECISIONS-AFTER-REVIEW.md`
(binding), `contract-gaps.md`, the eleven reviews in `reviews/` and the foundations commit
(`fix-foundations.md`). Each section below is the **complete** list for one fix builder.

## Rules for every fix builder

1. **Touch only your own package.** Your `src/giving/<package>/` folder(s), your own test
   folders (named in your section), and your build note `docs/build-notes/<package>.md`. Never
   edit `contracts/`, `migrations/`, `core/`, `db/`, `tests/fixtures/`, `tests/conftest.py`,
   `tests/tenancy/`, `tests/security/`, `tests/integration/test_*.py` at the top level,
   `docs/dev/package-contracts.md`, `docs/giving/BUILD.md`, or another package's files. If you
   think a shared file is wrong, stop and write it in your note: the foundations are meant to be
   complete, and a missing piece is a bug in them, not something to work round.
2. **The contracts are now final for the fix phase.** Every new Protocol member, field, code
   and constant is in `contracts/`, and every schema change is in
   `migrations/0002_after_review.sql`. Implement the contract as its docstring says; the
   docstring is the rule.
3. **R1-R7 apply everywhere** (`DECISIONS-AFTER-REVIEW.md`). In particular: every loop isolates
   each item (`giving.db.stuck.stuck_items` counts failures and sets items aside; alert with
   `AlertCode.ITEM_SET_ASIDE` once, when `StuckState.newly_set_aside`); record money first; no
   database transaction open across a processor call; every protection has a test that fails
   without it, proved by removal and listed in your note.
4. **Test against real neighbours (R6).** Use `tests/fixtures/real_stack.py`
   (`build_real_stack`, `ready_church`; pytest fixture `real_stack`) for every behaviour that
   crosses a package boundary. Use `tests/fixtures/strict.py` (`StrictAudit`,
   `allowed_decision`) only where no database is to hand. A stand-in of your own that accepts
   anything the real neighbour refuses is a review finding. Your old fakes may stay for unit
   tests, but each must enforce the neighbour's real rules (the reviews name the missing ones).
5. **Neighbours are being fixed at the same time.** Where your code calls a member a neighbour
   has not implemented yet (the `FIX-PHASE(<neighbour>)` markers say which), write the call to
   the contract, test it with the strict fakes or a narrow stand-in that obeys the contract's
   docstring exactly, and add the real-stack test marked `@pytest.mark.xfail(strict=True,
   reason="needs <package> fix")`; the integrator removes the marks after the merge. Never
   leave a real-stack test out.
6. **Remove every `# FIX-PHASE(<your package>)` marker** listed in your section, by doing what
   it says. A marker left in place is unfinished work.
7. The full `scripts/check.sh` passes with 100% line and branch coverage before you hand back.
   Small commits, Conventional Commit titles, the session's attribution lines. Hand back
   `docs/build-notes/<package>-fix.md`: each item below as done (with the test) or not done
   (with why); the removal proofs; what you need from a neighbour.

Severity marks below are the reviewers'. "Gap N" is the item in `contract-gaps.md` section 1;
"D N" is an item of `DECISIONS-AFTER-REVIEW.md`; "Rn" its rules.

---

## P01 tenancy (`src/giving/tenancy/`; tests: `tests/integration/test_tenancy_*.py`, `tests/unit/test_tenancy_rules.py`, `tests/property/test_tenancy_properties.py`)

**Findings (reviews/tenancy.md).**
- T1 HIGH audit actions refused: **fixed by the registry** (`contracts.audit.AUDIT_ACTIONS` has
  `settings.update`, `switch.church`, `church.status`, `processor.connect`). Keep the real-stack
  test (`tests/integration/test_real_stack.py`) passing; add `provider_account_id` to
  `processor.connect` data.
- T2 MEDIUM counter clash: fixed in foundations (`next_church_number`).
- T3 MEDIUM fee-rate bound: now in the contract (`FeeRates.__post_init__`) and the database. Show
  the plain refusal on the settings screen path; test it through `update_settings`.
- T4 MEDIUM policy lock-out: now refused by `ChurchPolicy` (`POLICY_FLOOR`, D18). Test that
  `ChurchAdmin.change_settings` returns `InvalidInput` and changes nothing.
- T5 MEDIUM jobs skip suspended churches: implement `TenancyApi.churches_for_jobs(conn, *,
  charging)` (D28); `active_tenants` = `charging=True`.
- T6 MEDIUM church lifts its own suspension in SQL: **fixed by migration 0002**
  (`set_tenant_status`). Map its `InsufficientPrivilege` to `PermissionDenied`; keep the Python
  check too, with a test each.
- T7 LOW gate does not lock: take `select ... from tenant_settings for share` in
  `require_giving_enabled`; document the global switch remains point-in-time.
- T8 LOW audit of settings records names only: add codes-only before/after for policy and fee
  rates **only within the registered keys** (`changed`); do not add keys (the registry is final
  for this phase), so record `changed` precisely (for example `["policy.widen.leader"]`).
- T9 LOW time zone changeable: refuse once the church has a succeeded gift (contract
  docstring of `create_church`).
- T10 LOW bad enum values raise `ValueError`: wrap as `InvalidInput`.
- T11 LOW dead/redundant protections M9, M11, M13: delete or test (count queries for M13).
- T12 LOW recording audit fake: replace with `StrictAudit` or the real writer (the foundations
  already made `Recorder.audit` strict).

**Gaps and decisions.** Gap 3 / D26: `create_church` calls the database function
`add_first_church_keys` in the same `service_tx`, with keys from a `FirstChurchKeys`
(`contracts.tenancy`) that `Tenancy` is built with (P02 supplies `vault.first_church_keys`;
until it exists, take a `FirstChurchKeys` in the constructor and test with a local one that
wraps through `LocalKeyVault`). Gap 6: `tenant_by_id`. Gap 14: split
`ChurchAdmin.connect_processor` into add (shows the endpoint address), set secret
(`ProviderAccountsApi.set_webhook_secret`), probe-and-activate. Gap 55: done in SQL; test the
church-scope refusals through `set_status`. Gap 57: errors include `PermissionDenied`. Gap 60 /
`ACTIVATION_ACTION`: activation guarded by `MANAGE_SETTINGS` with a fresh code. D27:
activation needs an active officer and both keys (SQL refuses; give the plain message). D35:
the switch screen's wording says that day's recurring gifts are skipped; `set_global_switch`'s
caller (I1) writes `switch.global` to every non-closed church.

**FIX-PHASE markers:** `src/giving/tenancy/service.py` (class `Tenancy`), and
`tests/fixtures/real_stack.py:ready_church` (tell the integrator in your note when
`create_church` makes keys and `connect_processor` is split; you may not edit the fixture).

**Neighbours to test against for real:** P10 `decide` and `AuditWriter`; P04 `ProviderAccounts`
on `FakeProviderRegistry`; P02 vault for the first keys.

**Must not touch:** anything outside `src/giving/tenancy/` and your test files.

---

## P02 vault and givers (`src/giving/vault/`, `src/giving/givers/`; tests: `tests/{unit,integration,security}/vault/`, `tests/{unit,integration}/givers/`)

**Findings (reviews/vault-givers.md).**
- F1 HIGH identity gate advisory: `read_identity` calls `contracts.authz.require_decision_for`
  exactly as the `GiversApi.read_identity` docstring says (D14). The `Decision` binding and
  minting are done in the contract; test that a decision for giver X, for another church, for
  `VIEW_TOTALS`, or redacting a name does not open giver Y.
- F2 MEDIUM erase races save: `for share` in `save_payment_method`, `for update` in `erase`;
  `erase` also sets every method `removed` (docstring).
- F3 MEDIUM other customer's card: refuse a state naming a customer when the giver has none,
  and in `set_customer_ref` refuse if a saved method names another customer.
- F4 MEDIUM resealer not CAS: the `Resealer` contract (now in `contracts.vault`) requires CAS
  or `share_church_keys` by every writer; make `ColumnResealer` compare-and-swap.
- F5 MEDIUM secrets in errors: parametrised security test over every raise site, walking
  `__cause__`/`__context__`.
- F6 MEDIUM wrap nonce untested: unit and Hypothesis tests (removal M2).
- F7 MEDIUM no key caching: unwrap each version once per rotation call (`open_with_key`).
- F8 LOW AAD not row-bound: accept and document (needs a format change; out of scope).
- F9 LOW wrap AAD lacks kind/version: document as accepted; the 0002 `tenant_keys` guard now
  refuses out-of-order versions (test M17 kek_id removal still needs a test).
- F10 LOW erased-giver reindex untested: test (removal M12).
- F11 LOW one bad value stops rotation: skip and count per row (contract `Resealer` docstring).
- F12 LOW `service_mac` from the current master version: derive from the lowest version.
- F13 LOW `__context__` holds plaintext: raise outside the `except`.
- F14 LOW `PROVIDER_API_KEY` openable by anyone: source-scan test that only `providers/` opens
  it.
- F15 LOW erasure semantics: `erase` removes methods (above); document what backups keep.

**Gaps and decisions.** Gap 3 / D26: add `vault.first_church_keys` (a `FirstChurchKeys`:
generate and wrap one seal and one index key; pure). Gap 13: `GiversApi.payment_method_by_ref`.
Gap 39: export `blind_index_versioned` to the contract's `BlindIndexVersionedFunction` (exists).
Gap 40: import `Resealer`/`Reindexer` from `contracts.vault` (delete the local copies; keep
`vault.rotation` re-exporting them). Gap 61: a `rewrap_church_keys(conn, tenant, vault, at)` for
a new master key (0002 grants it). Gap 62: the 0002 trigger needs new keys added before old ones
are retired: done in `add_key_version` by the foundations; keep it. D33: a bank awaiting
micro-deposits is saved `pending_verification` (it is) and never activates a schedule (P05/P06).

**FIX-PHASE markers:** `src/giving/givers/api.py` (class `Givers`);
`tests/integration/vault/support.py` (bind the test decisions to the church and giver opened).

**Removals that survived, to close:** M2, M5, M12, M17, M22.

**Neighbours to test against for real:** P10 `authz.decide` for the decisions you open with.

**Must not touch:** outside `src/giving/vault/`, `src/giving/givers/` and your tests.

---

## P03 ledger (`src/giving/ledger/`; tests: `tests/{unit,integration,property}/ledger/`, `tests/tenancy/ledger/`)

**Findings (reviews/ledger.md).**
- H1 HIGH card date by our clock: use `PaymentFacts.succeeded_at` for `gifts.succeeded_at` and
  `effective_date_for` (D1). Refuse `succeeded` without it (the field is now required).
- M1 MEDIUM different payment, same status: `Conflict` (contract `move_gift` docstring).
- M2 MEDIUM second attempt after money: refuse in `start_attempt` (contract docstring); no
  schema change was made for this, so the code check carries it, with a concurrency test.
- M3 MEDIUM moves not tied to attempts: check the attempt's outcome against `to`; implement
  `settle_unknown` (gap 82).
- M4 MEDIUM `set_checkout_ref` overwrites: `Conflict` (contract docstring); `at` stamps
  `updated_at` (the foundations made `at` an optional keyword; make it required now that callers
  pass it).
- M5 MEDIUM concurrent corrections: re-read on conflict and `Conflict` if different.
- M6 MEDIUM corrections over the gift: refuse when the sum would pass `total_cents`, under the
  gift's row lock (P08's self-check also counts it).
- M7 MEDIUM amount not checked: refuse `succeeded` unless `PaymentFacts.amount_cents ==
  total_cents` (D6).
- L1-L3 LOW untested locks/checks: tests (removals R16, R20, R29, R31).
- L5 LOW `church_of` in a single-church `service_tx`: refuse when `app_is_service()`.
- L6 note correction; L7 property test from events; L8 statement vs totals date: decided (D11,
  `statement_lines` docstring; totals now by recorded date via `breakdown`); L9 limits.

**Gaps and decisions.** Gap 16/17/18: `record_unmatched_payment` returns the id or `None`; new
reasons `GIFT_CANCELLED`, `METHOD_KIND_DIFFERS` (already in the reason table of
`ledger.machine`? no: those are unmatched reasons; the gift-event reasons
`OUTCOME_NEVER_CONFIRMED` (unknown→failed) and `RETRY_EXPIRED` (failed→cancelled) were added
to `machine.py` by the foundations). Gap 24, 69: docstrings now say it; tests. Gap 25:
`get_attempt`, `latest_attempt`. Gap 48 / D12: `breakdown(conn, *, year, zone, recorded_after,
recorded_until)` with exact giver sets per fund-month, by recorded time (the move's
`gift_events.occurred_at`; adjustments' `recorded_at`). D11: `unsettled_gifts_in_year`.
`list_adjustments` for P08. Gap 63: `at` on `set_next_attempt`. Gap 65: SQL done (test the
`Conflict` mapping in `resolve_unmatched_payment`). Gap 66: docstring. D36: `kept_as_new_gift`
is gone from the enum and the CHECK.

**FIX-PHASE markers:** `src/giving/ledger/api.py` (class `Ledger`; `set_checkout_ref`;
`set_next_attempt`).

**Removals that survived, to close:** R16, R20, R29, R31 (R9 accepted, say so).

**Neighbours to test against for real:** P02 `seal`/`open_sealed` (`real_stack`). Your callers
test you for real; keep `move_gift`'s refusals exactly as the contract says, they rely on it.

**Must not touch:** outside `src/giving/ledger/` and your tests.

---

## P04 providers (`src/giving/providers/`; tests: `tests/{unit,integration}/providers/`)

**Findings (reviews/providers.md).**
- P04-1 HIGH bank failure before success read as succeeded+returned: `FAILED` with its code
  (`PaymentState` docstring); Fake scenario `BANK_FAILS_BEFORE_SUCCESS` producing that shape.
- P04-2 HIGH events with no object id: `OTHER` with `object_ref = event_id` (contract); never
  fail a list page; Fake `emit_objectless_event`.
- P04-3 HIGH factory audit refused: **fixed by the registry**; also write
  `provider_account_id`, `key_version`, `purpose`. Test with the real `AuditWriter`.
- P04-4 HIGH probe incomplete: probe every `MoneyRoute`; count only a refusal whose message says
  the permission is missing; fill `Capabilities.refused_routes` (D29). The database now refuses
  an active account without every route.
- P04-5 HIGH names in the `stripe` logs: logger at WARNING, `propagate=False`, test (D30).
- P04-6 MEDIUM point-in-time probe: `ProviderAccountsApi.reprobe`.
- P04-7 MEDIUM same key, other parameters: Fake raises `OutcomeUnknown` (`FAKE_BEHAVES_LIKE_STRIPE`).
- P04-8 MEDIUM dispute statuses: `INQUIRY`, `PREVENTED`, `DisputeState.funds_withdrawn`.
- P04-9 MEDIUM bank failure code from the charge first.
- P04-10 MEDIUM lookup window: no tighter bound than the caller's `created_after`
  (`LOOKUP_SLACK`, 48 h, D2).
- P04-11 MEDIUM cursor expiry: raise `CursorExpired`.
- P04-12 LOW 200 not checked: `OutcomeUnknown` when amount or attempt differ.
- P04-13 LOW `expires_at=None` replay: require it or derive it from the request.
- P04-14 LOW `InvalidInput` escapes the lookup: `cannot_tell`.
- P04-15 LOW Fake differences: each clause of `FAKE_BEHAVES_LIKE_STRIPE`, with a test.
- P04-16 LOW probe inside the transaction: probe with no transaction open (R5).
- P04-17 LOW missing `tenant_id` filters in `accounts.py`.
- P04-18 LOW pin the API version; P04-19 source scan for money paths; P04-20 size first,
  require currency.

**Gaps and decisions.** Gap 10: the Fake's `PaymentMethodState` carries `mandate_ref=None`
like Stripe (the checkout result carries it). Gap 11 / D33: `CheckoutResult.method_ready`;
Stripe asks for instant verification. Gap 12: `fetch_payment_method` (done minimally; add
`ObjectGone`). Gap 14: `add_account(webhook_secret=None)` and `set_webhook_secret`. Gap 15: the
Stripe success URL gets `{CHECKOUT_SESSION_ID}` appended by `HttpsReturnUrls` (P05), not by
you; pass it unchanged. Gap 21 / D32: `ProviderFactory.verifier_for_account` (no key, no audit).
Gap 33: map a failed refund to `REFUND_FAILURE`, payout reversals to `PAYOUT_REVERSAL`, reserves
to `RESERVE`. Gap 37: `accounts_to_visit`. Gap 71: implement `FakeProviderControl.inject` (every
`Fault`), `emit_objectless_event`, `fail_payout`, `add_reserve`, and the new scenarios
`BANK_FAILS_BEFORE_SUCCESS`, `SERVER_ERROR`, `SUCCEEDS_THEN_INQUIRY`. Gap 72:
`probe_and_activate` stores `account_ref`. Every assumed Stripe behaviour carries a
`# VERIFY-WITH-STRIPE:` comment naming its line in `docs/dev/verify-with-stripe.md`.

**FIX-PHASE markers:** `src/giving/providers/fake.py` (new controls; `fetch_payment_method`),
`src/giving/providers/probe.py`, `src/giving/providers/stripe_provider.py`
(`fetch_payment_method`), `src/giving/providers/accounts.py` (class), `src/giving/providers/
factory.py` (class), `tests/unit/providers/test_providers_interface.py` (replace the
not-built test), `tests/unit/providers/test_providers_probe.py` (three places: a safe key is
usable once every route is probed).

**Removals that survived, to close:** R2 (duplicate signature header), R12, R13 (R14 is
redundant: say so or delete it).

**Neighbours to test against for real:** P02 `seal`/`open_sealed`, P10 `AuditWriter`
(`real_stack`).

**Must not touch:** outside `src/giving/providers/` and your tests.

---

## P05 checkout (`src/giving/checkout/`; tests: `tests/{unit,integration}/checkout/`)

**Findings (reviews/checkout.md).**
- F1 BLOCKER money not recorded when saving the method fails: record the money first, then save
  the method and activate the schedule in a savepoint that alerts and leaves the schedule
  `pending_setup` (D5, R4; `complete_checkout` docstring). Test with the real P02 refusing.
- F2 HIGH one failing checkout blocks the sweep: `expire_abandoned(tenant_id, *, at)` handles
  each row in its own `tenant_tx`, counts failures in `stuck_items`
  (`StuckKind.CHECKOUT_EXPIRY`), sets aside and alerts (R2).
- F3 MEDIUM other method kind refused by the ledger: record unmatched
  (`METHOD_KIND_DIFFERS`) with an alert (D5); fix the fake.
- F4 MEDIUM attempt not durable before the processor: `start(tenant_id, request, *, at)` in two
  transactions; settle orphans in `expire_abandoned` by replaying `create_checkout` with the same
  key (contract docstring; R5).
- F5 MEDIUM stored text may differ from shown: `GiftRequest.shown_text_sha256`; refuse on a
  difference.
- F6 MEDIUM return page amplifier: no processor call for a final gift; return `ReturnOutcome`.
- F7 LOW set-ups never complete from the return page: `HttpsReturnUrls` appends
  `?session_id={CHECKOUT_SESSION_ID}`; `NOT_FINISHED` when nothing changed.
- F8 LOW set-ups cancelled without asking: `SchedulerApi.set_setup_checkout` stores the page and
  account (implemented); ask the processor first; tell the giver.
- F9 LOW unmatched non-succeeded payments: only `succeeded` (D5, gap 16); subject is the
  returned `UnmatchedPaymentId` (gap 17).
- F10 LOW Unicode categories in names: refuse `Cc`, `Cf`, `Zl`, `Zp`.
- F11 LOW one long sweep transaction: per row (F2).
- F12 LOW `ready_schedules` starves: filter in SQL or block.
- F13 LOW failed first payment activates the schedule: only on `succeeded`/`processing`.
- F14 LOW `Completed.already`: true only when this call changed nothing (contract).

**Gaps and decisions.** Gap 10: save a bank method with `mandate_ref` from the checkout result
when the method state has none. Gap 11 / D33: refuse a completion with `method_ready=False`, plain
message, never activate. Gap 12: use `fetch_payment_method` (drop the made-up event). Gap 15:
`provider_for_account` with the page's account for set-ups. Gap 18: `GIFT_CANCELLED`. Gap 20 /
D5: one processor customer per giver, created under `LockName.CUSTOMER`
(`lock_text_for_ref(..., giver_id)`) before any hosted page. Gap 23:
`authorization_text_for_change`, `record_change_authorization`. Gap 25: read attempts through
`LedgerApi.get_attempt`/`latest_attempt`, not the table. Gap 90: semimonthly anchors in the
docstring; never a start date off the rule. D6: the amount taken equals the total, else
unmatched. D37, D38: wording (one-time bank: the processor's mandate, flagged for the attorney;
card wording matches the retry rules: tried up to three more times over five days). All
wording stays DRAFT. `succeeded_at` from `PaymentState.succeeded_at`, never `created_at` (the
interim stand-in) and never our clock.

**FIX-PHASE markers:** `src/giving/checkout/service.py` (class `CheckoutService`; the
`PaymentFacts` in `_complete_payment`).

**Removals that survived, to close:** R1 (needs a behavioural real-lock test), R3, R4, R5, R9,
R11, R12 (use the real outbox), R14.

**Neighbours to test against for real:** P01 tenancy, P02 givers, P03 ledger, P06 scheduler,
P08 reconcile (`get_rate_check`), P04 Fake, P11 outbox: the whole `real_stack`.

**Must not touch:** outside `src/giving/checkout/` and your tests.

---

## P06 scheduler (`src/giving/scheduler/`; tests: `tests/{unit,integration,crash}/scheduler/`)

**Findings (reviews/scheduler.md).**
- B1 BLOCKER 60 s clock skew becomes a second charge: lookup with
  `created_after = started_at - LOOKUP_SLACK` (48 h); and `NEVER_CONFIRMED` is never retried
  (D2): attempt `not_sent`, gift `failed` with `OUTCOME_NEVER_CONFIRMED`, `GIFT_NOT_CONFIRMED`
  to the giver, `OUTCOME_NEVER_CONFIRMED` alert to officers; the schedule goes on. Make the
  harness honour `created_after` and add a skew test.
- H1 HIGH past run dates catch up: `run_day` refuses any date but the church's real today (D3);
  `MAX_DAYS_LATE` (now in the contract) from the real today; the ceiling per real day.
- M1 MEDIUM retries without age limit: `RETRY_EXPIRES_AFTER` (D4): cap retry dates and cancel
  expired retries with `RETRY_EXPIRED`, telling giver and officers.
- M2 MEDIUM a live run losing its lock: write only if the attempt is still `started`
  (`finish_attempt`'s contract now refuses); check the run row before each item; alert on an
  `unknown` gift with nothing open.
- M3 MEDIUM late failures not reported: `record_failure` is now the contract's single owner (D7);
  in `_advance`, block schedules and send `payment_method_blocked` properly.
- M4 MEDIUM lookup checks untested: tests (removals M2-M5).
- L1-L8 LOW: reschedule an erroring resolver item and set it aside (R2); orphan sweep in the
  resolver for every church including suspended (D28: `churches_for_jobs(charging=False)` is
  the integrator's loop, you only must not charge them); start dates on the rule; bound
  `start_date`; `Conflict` not raw DB errors; check the answer's amount via `fetch_payment`;
  rename the crash hook; several schedules in every loop.

**Gaps and decisions.** Gap 22: `record_failure` contract (savepoint, removed methods skipped,
counts failed and requires_action). Gap 23: `change_schedule` (moved `ScheduleChange` into the
contract; keep using it from there). Gap 15: `set_setup_checkout` is implemented by the
foundations (test it more if you change it). Gap 28: ceiling meaning (contract `Limits`). Gap
29: unlock explicitly with `ADVISORY_UNLOCK` (contract); no pooler. Gap 31: document. D35:
switched-off days are skipped for good (`GIFT_SKIPPED` to the giver and the alert). R1: every
final failure alerts (`GIFT_FAILED_FINAL`). `PaymentFacts.succeeded_at` and `amount_cents` from
`fetch_payment` after a synchronous success (the `ChargeResult` has neither), never our clock.

**FIX-PHASE markers:** `src/giving/scheduler/charging.py` (two: the `PaymentFacts`, the retry
cap), `src/giving/scheduler/resolver.py` (`NEVER_CONFIRMED`).

**Removals that survived, to close:** M2, M3, M4, M5 (real gaps); for M6, M7, M9, M11, M12 test
each layer alone or delete the redundant one and say why.

**Neighbours to test against for real:** P01, P02, P03 (`real_stack`; the review already ran
your suite on the real ledger), P04 Fake through the factory, P11 outbox.

**Must not touch:** outside `src/giving/scheduler/` and your tests.

---

## P07 webhooks (`src/giving/webhooks/`; tests: `tests/{unit,integration}/webhooks/`)

**Findings (reviews/webhooks.md).**
- F1 HIGH late blocking failure on a removed method rolls back the gift: call
  `SchedulerApi.record_failure` after moving the gift (D7); its side effects are in its own
  savepoint.
- F2 HIGH one unanswerable event pins catch-up: `ObjectGone` is permanent; after
  `EVENT_SET_ASIDE_AFTER_TRIES` (or at once for `ObjectGone`) finish `failed`, alert, move on;
  `CursorExpired` resets the cursor and alerts.
- F3 HIGH `failed` is silent: `AlertCode.EVENT_FAILED` in the same transaction (R1).
- F4 MEDIUM one account stops catch-up of all: isolate per account.
- F5 MEDIUM unsigned posts open keys and write audit rows: verify first with
  `ProviderFactory.verifier_for_account`; bind only after; refusals raise inside the
  transaction (D32).
- F6 MEDIUM divergent retry rules: delete `_after_recurring_failure`; use `record_failure` (D7).
- F7 MEDIUM note correction.
- F8 MEDIUM transaction across HTTP: claim and commit, fetch, apply in a new transaction (R5).
- F9 LOW late success of a finished attempt: unmatched when another attempt is open (the ledger
  now refuses it too).
- F10 LOW dispute inquiries: book a dispute only when `funds_withdrawn`.
- F11 LOW full return after a partial refund: the ledger refuses the excess; record and alert.
- F12 LOW 404/400 oracle: identical bodies are I1's; P07 does nothing more.
- F13 LOW reads `gift_attempts` directly: use `LedgerApi.get_attempt`.
- F14 LOW fixture uses the wrong reason: fixed by moving to `real_stack`.

**Gaps and decisions.** Gap 13: apply `payment_method.*` events through
`GiversApi.payment_method_by_ref` and `set_payment_method_status`, then
`SchedulerApi.block_schedules_using`. Gap 16: record unmatched only when `succeeded`; duplicate
when the gift has a different `payment_ref` whatever its status. Gap 17: subject = returned id.
D31: no object id or a kind we do not act on → `skipped` (new outcome) and 200. D1: use
`PaymentState.succeeded_at` (no fallback once P04 sets it). D6: amount check also for gifts
found by `payment_ref`. `WebhookService` is now built with `scheduler=` (wiring map).

**FIX-PHASE markers:** `src/giving/webhooks/apply.py` (two: the retry rule; `succeeded_at`).

**Removals that survived, to close:** M06, M11, M20.

**Neighbours to test against for real:** P03 ledger, P05 checkout, P02 givers, P06 scheduler,
P08 reconcile, P04 factory and Fake (`real_stack`).

**Must not touch:** outside `src/giving/webhooks/` and your tests.

---

## P08 reconcile (`src/giving/reconcile/`; tests: `tests/{unit,integration,property}/reconcile/`)

**Findings (reviews/reconcile.md).**
- F1 HIGH payout failing after sign-off unflagged: write a `payout_status_changes` row, alert
  `PAYOUT_REOPENED`, audit `payout.reopened` (D8); include status in the self-check.
- F2 HIGH resolved unmatched explains anything: exactly one charge line of its amount, once (D8).
- F3 HIGH rate check loses updates: lock the row (D9; `LockName.RATE_CHECK` if you need more).
- F4 HIGH re-sent failed payout and reserves block the month: `PAYOUT_REVERSAL` explained by a
  recorded failed payout; `RESERVE` and the rest acknowledged by an officer
  (`acknowledge_line`, D8).
- F5 MEDIUM sign-off before the last pull: refuse unless a pull finished after month end plus
  settle days (record the pull time where you already can; no schema was added for it, so use
  `scheduler_runs`-style bookkeeping you own: if you find you need a column, stop and say so).
- F6 MEDIUM totals before the payouts lock: take `lock_church_payouts` first.
- F7 MEDIUM look-back unbounded, in one transaction: cap it; fetch outside transactions; alert
  only on a verdict change.
- F8 MEDIUM fees never checked: each charge line's net = gross - fee and gross = the gift's total
  (D8); flag fees that differ from `fee_rate_for`'s.
- F9 LOW indistinguishable fees: not clean; and a gift under `RATE_CHECK_MIN_CENTS` is never
  clean (D9). F10 LOW the approval day. F11-F12 LOW tests (removals 15, 20, 23, 24). F13 LOW no
  `payment_ref`: mismatch. F14 LOW re-check line sets. F15 LOW assert the identity. F16 notes.

**Gaps and decisions.** Gap 32: `rate_check_payments` (count each payment once) and
`rate_check.last_counted_payment_ref`. Gap 33: `REFUND_FAILURE` category. Gap 34 / D8:
`acknowledge_line` (code, sealed note, by, once; the 0002 trigger enforces once). Gap 35:
`record_rate_applied`. Gap 37: every non-pending account (`accounts_to_visit`). D13:
`deposit_lines` for `authz`. R1: the self-check counts failed events, over-corrected gifts and
set-aside `stuck_items`. Read policy through `TenancyApi.get_policy` (tenancy review). A
`Resealer` for `payout_lines.ack_note_sealed` and `payout_status_changes.ack_note_sealed`.

**FIX-PHASE markers:** `src/giving/reconcile/service.py` (class `Reconciler`),
`src/giving/vault/rotation.py:61` (the resealer you supply; you do not edit that file).

**Neighbours to test against for real:** P03 ledger, P04 Fake (`fail_payout`, `add_reserve` once
P04 lands), P11 outbox, P01 tenancy.

**Must not touch:** outside `src/giving/reconcile/` and your tests.

---

## P09 auth (`src/giving/auth/`; tests: `tests/auth/`)

**Findings (reviews/auth.md).**
- H1 HIGH no reindexer/resealer: `AuthApi.reindexers()`/`resealers()` for `users` (D24) and the
  `sign_in_requests` reindexer (marks old-version queued rows processed).
- H2 HIGH timing reveals a known email: `request_link` writes a `sign_in_requests` row and does
  nothing else; `process_sign_in_requests` (under `LockName.SIGN_IN_QUEUE`, unlocked
  explicitly) does the rest (D22).
- M1 MEDIUM no lockout: five wrong codes lock 15 minutes (`users.totp_failures`,
  `totp_locked_until`), audited (`sign_in.code_refused`, `sign_in.locked`), officers alerted
  (`SIGN_IN_LOCKED`) (D21).
- M2 MEDIUM no token rotation at code confirmation: `confirm_totp` returns a new `NewSession`
  (D20).
- M3 MEDIUM `enrol_totp(user_id)`: takes the session token.
- M4 MEDIUM per-user limit unproved: test across two sessions (removal R6).
- M5 MEDIUM index without the key lock: `share_church_keys` + `blind_index_versioned`.
- M6 MEDIUM `stepped_up_at` as "confirmed": `code_confirmed_at` (0002) for the first code,
  `stepped_up_at` only for `step_up=True` (D20); `principal_for` reads `code_confirmed_at`.
- L1 sign-out everywhere kills links; L2 purge `rate_buckets` and processed requests in
  `purge_expired`, key IPv6 by /64 (`address_key`); L3 `redeem_link(expect=)`; L4 / D23
  `reset_authenticator`; L5 `SIGN_IN_LINK_PER_EMAIL_ALL_CHURCHES`; L6 I1; L7 tests (removals R2,
  R4, R9, R10, R12; R1 is defence in depth: say so); L8 I1; L9 note.

**Gaps and decisions.** Gap 9: `invite_user`, `disable_user`, `pending_user_for`,
`redeem_link(previous_token=)`, `purge_expired` are now on `AuthApi`. Gap 41: superseded by
`code_confirmed_at`. Gap 44 / D23: `reset_authenticator` (another officer; the operator alone for
an only officer, with `operator_access_notice`). D25 / gap 5: `SESSION_COOKIE_PATH`. D16:
`principal_for` counts roles with `effective_at <= at`.

**FIX-PHASE markers:** `src/giving/auth/repo.py` (`mark_stepped_up`),
`src/giving/auth/service.py` (class `AuthService`), `src/giving/vault/rotation.py:70` (the
reindexer you supply; you do not edit that file).

**Removals that survived, to close:** R2, R4, R6, R9, R10, R12 (R1: defence in depth).

**Neighbours to test against for real:** P02 vault and givers, P11 outbox, P10 roles
(`real_stack`; your conftest uses fakes of P02 and P11: move the boundary tests to the real
ones).

**Must not touch:** outside `src/giving/auth/` and `tests/auth/`.

---

## P10 authz and audit (`src/giving/authz/`, `src/giving/audit/`; tests: `tests/{unit,integration,property}/{authz,audit}/`)

**Findings (reviews/authz-audit.md).**
- F1 BLOCKER totals across calls: build `TotalsApi` exactly as its docstring (D12, ADR 0035):
  one standard breakdown, published snapshots (`totals_snapshots`, `totals_snapshot_cells`),
  the three hiding rules, exact giver sets from `LedgerApi.breakdown`; `view_totals` takes no
  range or tree. Make `protect_totals` private. Property test over sequences of snapshots.
- F2 BLOCKER deposits gift by gift: `DepositsApi` (D13): sums by fund with "other funds"
  merging; `VIEW_DEPOSITS` redacts `INDIVIDUAL_AMOUNT`; lines only through
  `VIEW_DEPOSIT_LINES` (steward, reason, step-up, logged first). Update the decide table.
- F3 HIGH lower-bound counts: exact counts at every node (they come exact from the ledger now).
- F4 HIGH read audit rolls back: write read-type entries (look-up, lines, exports, views) in
  their own committed transaction before returning data (D15).
- F5 HIGH sock-puppet steward: steward grants wait 24 h (SQL), every officer alerted
  (`STEWARD_GRANTED`), cancellable (`role_remove` writes `role.grant_cancelled`).
- F6 HIGH role writes without audit: **fixed by migration 0002** (`role_grant`, `role_remove`);
  `Roles` already calls them. Implement `roles_of(..., at=)` and `pending_grants`.
- F7 MEDIUM forged/backdated entries: `append_audit` refuses backdating and stamps
  `recorded_at`; the verifier reports entries whose `occurred_at` and `recorded_at` differ by
  more than the allowance. Say in your note what the program's own login can still forge.
- F8 MEDIUM tail truncation window: the head goes in every officer email and a weekly
  `AUDIT_DIGEST` (D17; P11 sends, you supply `chain_head`).
- F9 MEDIUM resource kind unchecked: a table of allowed kinds per action; `TOTAL_FIGURE` for every
  `VIEW_TOTALS`.
- F10 MEDIUM steward widened sees identity without a reason: require reason and step-up whenever
  identity is unredacted for a non-own-record action.
- F11 MEDIUM one officer rewrites policy: `check_policy_change(old, new)`: alert on any change;
  refuse widening identity-bearing or `manage_users` actions without a second officer (call it
  from your side; P01 calls it from `ChurchAdmin` once you export it: say so in your note).
- F12 MEDIUM decisions unbound: done in the contract (D14).
- F13 MEDIUM several figures per node: show `net_cents` only (contract `TotalsCell`).
- F14 MEDIUM probing leaves no trace: log refusals and failed look-ups in their own committed
  transaction.
- F15 LOW threshold untested (removals M12, M28); F16 LOW last active officer (SQL now too; fix
  `remove_role`'s count); F17 LOW export ids: D19 keeps giver ids in the audit export; F18 LOW
  value types per key: not in this phase (the registry is final), say so.

**Gaps and decisions.** Gap 1, 2: the registry (done; `audit/actions.py` derives from it). Gap
8: build `AuditWriter(seal=...)` everywhere; drop the by-name lookup. Gap 47: done. Gap 48:
`breakdown`. Gap 49 / D19: names in the church export only to the steward with a reason. Gap
52: log denials (F14). Gap 53: `switch.global` is registered; I1 writes it. D18: the floor is in
the contract. D39: test the scan (`tests/security/test_audit_registry.py`) keeps passing.

**FIX-PHASE markers:** `src/giving/authz/__init__.py` (TotalsApi, DepositsApi, D15),
`src/giving/authz/decide.py` (deposits, resource kinds), `src/giving/authz/roles.py` (two).

**Removals that survived, to close:** M12, M28.

**Neighbours to test against for real:** P03 `breakdown`, P08 `deposit_lines`, P02 vault for
sealed notes, P11 outbox for the steward alert (`real_stack`).

**Must not touch:** outside `src/giving/authz/`, `src/giving/audit/` and your tests.

---

## P11 notify (`src/giving/notify/`; tests: `tests/{unit,integration}/notify/`)

**Findings (reviews/notify.md).**
- N1 HIGH queued statement not corrected: `reissue_for_giver` re-makes queued and sent years;
  a superseded queued version is cancelled (D11).
- N2 HIGH statements before bank gifts settle: `issue_year` refuses while
  `LedgerApi.unsettled_gifts_in_year` is not zero; re-issue when a gift succeeds into a year with
  statements (D11).
- N3 MEDIUM rerun/delivery race: `LockName.STATEMENT` per (giver, year), re-read under it.
- N4 MEDIUM given-up statement never re-sent: `STATEMENT_UNSENT` alert; re-queue with a try
  number in the key; `resend_statement` (gap 77).
- N5 MEDIUM address changed after queueing: re-open and compare at send time.
- N6 MEDIUM erased giver still mailed: cancel at send; wipe `recipient_sealed` of unsent rows.
- N7 MEDIUM one row stops all mail: per-row isolation, `stuck_items` (`OUTBOX_EMAIL`) (R2).
- N8 MEDIUM id spelling: fixed in the contract (`dedupe_key_for` canonicalises ids).
- N9 MEDIUM statement vs totals meaning: decided (D11; `statement_lines` docstring); test
  against `LedgerApi`, not hand SQL.
- N10 LOW print/email race; N11 LOW drop `:` from `_CODE`; N12 LOW re-check the authorization
  at send; N13 LOW `mark_printed` church check; N14 LOW one giver per transaction; N15 LOW
  receipt wording; N16 LOW a `Resealer` for `outbox_emails.params_sealed` and
  `recipient_sealed` (D24 for P09's tables; yours by the `Resealer` contract).

**Gaps and decisions.** Gap 4: `Outbox` is the `EnqueueEmail` (docstring). Gap 6: links through
`SlugLookup` (`contracts.email`; `tests/fixtures/real_stack.PoolSlugs` shows the I1 shape).
Gap 75 / D27: no active officer → the profile's contact address, recorded. Gap 77:
`STATEMENT_RESEND`. Gap 78: `reissue_for_giver` is the daily job's call. D17: every officer email
shows the chain head; `AUDIT_DIGEST` weekly. Templates for the four new kinds
(`GIFT_NOT_CONFIRMED`, `GIFT_SKIPPED`, `STATEMENT_RESEND`, `AUDIT_DIGEST`) and words for the new
alert codes (DRAFT words were added by the foundations; review them). R1: the delivery loop
alerts on a given-up email.

**FIX-PHASE markers:** `src/giving/notify/outbox.py` (new kinds),
`src/giving/notify/statements.py` (class `Statements`).

**Removals that survived, to close:** M2 (zone year), M7 (receipt status), M11 (giver name
cleaned), M16 (the N1 fix).

**Neighbours to test against for real:** P02 givers, P03 ledger, P01 tenancy, P10 decide
(`real_stack`; your `FakeLedger` must give way to the real one for the PLAN 6.7 set).

**Must not touch:** outside `src/giving/notify/` and your tests.

---

## For the integrator (not a fix builder)

Everything marked (d) in `contract-gaps.md` stays with I1: cookie `Path=/c/<slug>`
(`SESSION_COOKIE_PATH`), the webhook and return-page rate limits (`WEBHOOK_PER_CHURCH`,
`WEBHOOK_PER_ADDRESS`, `RETURN_PAGE_PER_ADDRESS`, counted before the call), the jobs table
(`churches_for_jobs(charging=False)` for every job but the daily run), `switch.global` to every
church, operator commands writing `operator.access`, the weekly digest job, the statement
re-issue job, and removing the `xfail` marks once all eleven fixes are merged.
