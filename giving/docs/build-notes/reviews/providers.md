# Review: P04 Providers (`giving/src/giving/providers/`)

Reviewer: adversarial review session, 2026-12-05, merged tree `claude/inspiring-gates-79ar6p` at `f164f9d`.
Experiments ran in a scratch copy (`/tmp/claude-0/s/782697927357/scratchpad/review-providers/giving`),
with a throwaway PostgreSQL 16 started and stopped with `scripts/dev-postgres.sh`. The port was random, not
55404, because the script does not let you choose one. Its data directory was under `/tmp/giving-pg.*`
because the postgres user cannot reach the scratchpad. The package suite passed in the scratch copy:
396 passed. The reviewer's own experiments are in
`tests/unit/review/test_review_exp.py` (E1 to E10) and `remove.py` in the scratch folder. Nothing in the
repository was changed except this file.

## Findings

Severity follows the brief. Status: **D** means demonstrated by a test or command in the scratch copy.
**S** means suspected: the code does what is described, but whether it matters depends on Stripe behaviour
that has not been verified.

| ID | Sev | What | Evidence | Fix |
|---|---|---|---|---|
| P04-1 | HIGH (S) | **A bank debit that fails *before* it succeeds is read as `succeeded` + `returned_after_success`.** `payment_state` treats any bank charge with a `failure_balance_transaction` as "returned after success" and forces `SUCCEEDED`, whatever the PaymentIntent's status. ACH debits are credited to the pending balance when created, so a debit that goes from processing to failed (R01 on the first try) most likely also carries a `failure_balance_transaction` with `reporting_category=charge_failure`. The result: the gift is recorded as succeeded, a receipt goes out, and the PLAN 4.2 insufficient-funds retry never runs, so the gift is lost. The FakeProvider models `bank_fails` as plain FAILED, so no test can see this. | `stripe_shapes.py:229-235`. E3: a PI with `status=requires_payment_method`, `last_payment_error`, charge `status=failed` and `failure_balance_transaction` reads as SUCCEEDED + returned. Removal R12 (drop the BANK condition) is caught by no test. | Use the presence of the failure transaction only to flag. Report `FAILED` with a flag (or a new `failed_after_credit`), and let the ledger choose between "return adjustment" and "failed" from the gift's own state (it knows whether it was already `succeeded`). At minimum, require `charge.status == "failed"` and that a `charge.succeeded` has been seen. Add a Fake scenario that produces this exact shape. Verify in test mode first (assumption 8). |
| P04-2 | HIGH (D) | **Genuine Stripe events whose object has no `id` are rejected, and they break the catch-up job permanently.** `kind_and_ref` requires `data.object.id`. `balance.available` (a Balance object has no `id`; confirmed in `stripe/_balance.py`), `tax.settings.updated`, `cash_balance.funds_available` and `billing.alert.triggered` have none. `verify_webhook` answers `WebhookRejected`, so Stripe retries for three days and then disables the endpoint, which stops *all* webhooks. `GET /v1/events` lists every event type, whatever the endpoint subscribes to, so `list_events_since` raises `ProviderError` on the first such page every time and the cursor can never move past it. Missed webhooks are then never filled in, and gifts stay pending or unknown. | `events.py:303-317`, `stripe_provider.py:347-356, 395-397`. E1: a signed `balance.available` body raises `WebhookRejected`. E2: a list page holding it raises `ProviderError`. | Read the id with `opt_text`. An event whose object has no id is `OTHER` with `object_ref` = the event id, or else skipped. Never fail a whole list page over one unknown event. Add a fixture and a Fake event of this shape. |
| P04-3 | HIGH (D) | **The factory's audit entry is refused by P10's real writer, so at integration every `provider_for` / `provider_for_account` raises `InvalidInput` and no gift, webhook or payout can be processed.** The factory writes `data={"processor","mode"}`. `audit/actions.py:50` allows only `{"provider_account_id","key_version","purpose"}` for `provider.key_opened`, and `audit/writer.py:85-89` refuses any extra key. The P04 integration test uses an in-test stand-in for the writer, so it passes. | `factory.py:127-135`. E10: `audit.writer._check(SYSTEM actor, "provider.key_opened", {"processor":..., "mode":...})` raises "audit data keys not allowed". | Write `{"provider_account_id": str(id), "key_version": 1, "purpose": "provider.api_key"}` (one entry per opened secret, or a list), or have P10 widen the allow-list. Run the integration test with P10's real `AuditWriter`. |
| P04-4 | HIGH (S) | **The probe can report an unsafe key as safe: it tests one route per power and leaves other money-moving powers untested.** Refunds are tried only at `POST /v1/refunds`. PLAN 1.3 itself says "refunds live under Charges: Write", and `POST /v1/charges/{id}/refunds` and `/v1/charges/{id}/refund` are never tried. Charges write is not tried at all. Top-ups, balance transfers, Issuing (spending), Treasury outbound payments and transfers, and application-fee refunds are not tried, although PLAN 1.3 requires them to be None. Any 403 counts as "absent" without checking that it is a *permission* error for *this* key. | `probe.py:88-108`; PLAN 1.3 table. | Add harmless probes (a made-up id, or no parameters) for `POST /v1/charges/ch_<probe>` (update), `/v1/charges/ch_<probe>/refunds`, `POST /v1/payouts` (no parameters), `/v1/topups`, `/v1/issuing/cards`, `/v1/treasury/outbound_payments`, `/v1/treasury/outbound_transfers` and `/v1/accounts/<own>` (update). Count as "absent" only a 403 whose message carries Stripe's "does not have the required permissions" or `rak_` text. Anything else fails closed. |
| P04-5 | HIGH (D) | **Givers' names and emails reach the logs through the `stripe` library.** The library calls `logger.debug("API response body", body=...)` and `logger.info(error_message=...)` on the `stripe` logger whatever `stripe.log` is set to. A payment method, Checkout Session or expanded charge carries `billing_details` and `customer_details`. Nothing in `src/` raises the `stripe` logger's level, so any root config at INFO or DEBUG copies these into the logs (S10). | `stripe/_api_requestor.py:511-517, 871-904`; `stripe/_util.py:54-65`. E7: with caplog at DEBUG, `fetch_event_object` puts `jane@example.org` in the log, and at INFO an error message naming a person does too. | In `providers/stripe_api.py`, set `logging.getLogger("stripe").setLevel(logging.WARNING)` and `propagate=False`, or add a filter. Add a test that asserts nothing below WARNING is emitted. The integrator's log-scan test (S10) must run with the stripe path. |
| P04-6 | MEDIUM (S) | **Probe results are point-in-time.** A restricted key's permissions can be edited in the Stripe dashboard after activation. Nothing re-probes, either at start-up (S5: "refuses to start with a key that can do more") or on a schedule. | `accounts.py:280-306`; no other caller of `probe_capabilities`. | Add `reprobe(conn, account_id)`. If it is no longer safe, set the account `pending` or switch the church off and alert. P06 or I1 runs it daily and at start-up. |
| P04-7 | MEDIUM (D) | **The Fake and Stripe disagree on "same key, other parameters".** The Fake raises `ProviderError` ("nothing happened"). StripeProvider raises `OutcomeUnknown`, correctly, because the first request did run. Tests on the Fake teach callers the wrong meaning. | `fake.py:316-319` versus `stripe_provider.py:450-456`. E4. | Make the Fake raise `OutcomeUnknown` (or a distinct `IdempotencyConflict`). |
| P04-8 | MEDIUM (S) | **Dispute statuses are incomplete.** `prevented` and `appeal_*` are in the pinned library's type and map to OPEN. Combined with P07 (`webhooks/apply.py:433-456`: a DISPUTE adjustment on any dispute, and a reversal only on WON), a `prevented` dispute stays "money taken" for ever. Its automatic refund then adds a REFUND adjustment as well: counted twice, or refused by the adjustments cap so the webhook fails repeatedly. Inquiries (`warning_*`) are also booked as money taken although no funds move. | `stripe_shapes.py:112-116, 415`; `stripe/_dispute.py:556-568`. E9. | Map `prevented` to a closed state with no funds withdrawn. Add `funds_withdrawn: bool` to `DisputeState` (from `balance_transactions`, or inquiry vs. chargeback) so P07 books money only when it moved. This is a contract change. |
| P04-9 | MEDIUM (S) | **The ACH failure code is taken from `last_payment_error` before `charge.failure_code`.** For asynchronous failures the PI's error code may be generic, so every bank failure would read as `OTHER`, and the retry rules key on the code. | `stripe_shapes.py:198-210`. | For bank, prefer `charge.failure_code`. Verify in test mode. |
| P04-10 | MEDIUM (S) | **The lookup window is our clock minus one minute.** `created[gte]` is `created_after` exactly. If our clock runs more than a minute ahead of Stripe's, the payment is missed, the lookup says `not_found`, the attempt becomes `not_sent` and the gift is charged again. The metadata filter is exact, so a wider window costs nothing. | `stripe_provider.py:276-292`; contract `provider.py` ("started_at minus a minute"). | Subtract a generous margin (for example a day) inside the provider. Rely on the exact `giving_attempt` match. |
| P04-11 | MEDIUM (S) | **The catch-up cursor expires.** Stripe keeps events for 30 days. A cursor older than that makes every `list_events_since` fail (`ProviderError`) for ever. Neither P04 nor the contract has a recovery path. | `stripe_provider.py:345-356`. | On "no such event", raise a distinct error. P07 then resets to `None`, reads the retained window and alerts. |
| P04-12 | LOW (D) | **`charge_saved` trusts a 200 without checking it.** The amount, currency-less shapes and the `giving_attempt` metadata are not compared with the request. | `stripe_provider.py:250-260`. E6: an answer of 999999 cents with another attempt id is accepted as SUCCEEDED. | If `amount != req.amount_cents` or metadata ≠ ours, raise `OutcomeUnknown`, and do the same in `find_payment_for_attempt`. |
| P04-13 | LOW (D) | **The contract's "identical `create_checkout` returns the same page" fails when `expires_at=None`.** `expires_at` is taken from `clock.now()` per call, so a replay sends other parameters and Stripe answers 400 `idempotency_error`. The Fake compares `None == None` and returns the page. P05 always passes `expires_at`, so the bug is latent. | `stripe_provider.py:177-179`. E5. | Require `expires_at`, or derive it from the request only. |
| P04-14 | LOW (D) | `find_payment_for_attempt` lets `InvalidInput` (from `_ref` on an odd id) escape, although the hand-back says "cannot_tell for any error". | `stripe_provider.py:294-296`. E8. | Also catch `InvalidInput`, and return `CANNOT_TELL`. |
| P04-15 | LOW | The Fake keeps idempotency keys per endpoint. Stripe keeps them per account across endpoints and refuses a key reused on another endpoint. The Fake has no stored-5xx replay. Its ACH refunds succeed at once, whereas Stripe's are pending. Its detach of an unknown method succeeds, whereas Stripe answers 404, which StripeProvider turns into `ProviderError`. | `fake.py:362-363, 603-613, 812-819`. | Make the Fake match each case or document it. |
| P04-16 | LOW | `probe_and_activate` makes up to 7 network calls (30 s timeout each) inside the church's transaction while holding `FOR UPDATE` on the row. | `accounts.py:286-290`. | Probe outside the transaction, then re-lock, re-check `pending` and store. |
| P04-17 | LOW | The UPDATE and SELECT statements in `accounts.py` rely on row security alone: no `tenant_id =` filter. The "disable the previous active" update would disable every church's account if run without RLS. The factory gained a filter after the builder's own experiment; accounts did not. | `accounts.py:297-305, 314-322`. | Add `and tenant_id = %s`. |
| P04-18 | LOW | The API version is not pinned. A library bump silently changes every response shape. | `stripe_api.py:155`. | Pass `stripe_version=` explicitly and test it. |
| P04-19 | LOW | Nothing stops future code inside `providers/` from calling `/v1/refunds`, `/v1/payouts` (POST), `/v1/transfers` or `external_accounts` through the generic `LibraryStripeApi.request`. The interface test checks method names only. | `stripe_api.py:160-181`; `test_providers_interface.py`. | Add a source scan or a wrapper that refuses POSTs to those paths outside `probe.py`. |
| P04-20 | LOW | The HMAC runs over the whole body before the 1 MiB check. `_usd` accepts an object with no `currency`. | `signature.py:256`; `events.py:343`; `stripe_shapes.py:149-152`. | Check the size first. Require `currency` where Stripe always sends it. |

Counts: BLOCKER 0, HIGH 5, MEDIUM 6, LOW 9.

## Removal experiments (reviewer's, `remove.py`)

One textual change each, then the named tests were run.

| # | Protection removed | Test run | Result |
|---|---|---|---|
| R1 | signature: `abs(age)` → `age` (future timestamps) | signature tests | caught |
| R2 | signature: duplicate `Stripe-Signature` header refused → first one used | signature + stripe tests | **STILL PASSES** |
| R3 | signature: every candidate compared → first only | signature tests | caught |
| R4 | probe: answer that proves nothing → "no power" | probe tests | caught |
| R5 | probe: 401 read as "no power" | probe tests | caught |
| R6 | probe: checkout-session check dropped | probe tests | caught |
| R7 | charge: 409/idempotency error → known failure | stripe tests | caught |
| R8 | charge: 402 with a PI → PROCESSING | stripe tests | caught |
| R9 | lookup: pages after the first ignored | stripe tests | caught |
| R10 | events: list not reversed to oldest first | stripe tests | caught |
| R11 | events: cursor paging from the wrong end | stripe tests | caught |
| R12 | shapes: "returned after success" for any kind, not only bank | stripe tests | **STILL PASSES** |
| R13 | shapes: `payment_ref` reported for an *open* checkout | stripe tests | **STILL PASSES** |
| R14 | shapes: `net == gross − fee` check removed | stripe tests | **STILL PASSES** (redundant: `PayoutLine.__post_init__` also checks) |
| R15 | shapes: failed card PI read as `requires_action` | stripe tests | caught |
| R16 | Fake: `timeout_after_charge` keeps no key | fake tests | caught |
| R17 | Fake: checkout replay makes a new page | fake tests | caught |
| R18 | accounts: old active account not disabled | accounts integration | caught |
| R19 | StripeProvider: live mode from the key ignored | provider unit tests | caught |
| R20 | search: `created>=` dropped from the query | stripe tests | caught |
| R21 | detach: any 400 read as "already detached" | stripe tests | caught |
| R22 | Fake: bank debit succeeds at once | fake tests | caught |

These confirm the builder's own table (section 5). The gaps are R2, R12 and R13. Tests that assert on mocks:
the factory and accounts integration tests use stand-ins for P02's `seal`/`open_sealed` and P10's `audit`,
which is how P04-3 got through.

## The 19 assumed Stripe behaviours, ranked (most likely wrong × worst if wrong, first)

Each was compared with `stripe==17.1.0` in the venv (types, `_api_requestor.py`) and with Stripe's
documented behaviour as known to the reviewer.

| Rank | # | Assumption | Likely wrong? | If wrong | Note |
|---|---|---|---|---|---|
| 1 | 8 | Return after success = `failure_balance_transaction` | **Medium-high** | Failed debit booked as succeeded; no retry (P04-1) | The discriminator probably also fires for pre-success ACH failures. |
| 2 | 18 | Probe: 403 means absent; one route per power; the account named in the 403 | Medium | **An unsafe key reported safe** (P04-4); or every key stuck pending | The library maps every 403 to `PermissionError` (`_api_requestor.py:555`), whatever its cause. The refund route under Charges:Write is untested. |
| 3 | 14 | Events list: newest first, `ending_before`, 30 days, unknown cursor is an error | **High (in effect)** | Catch-up broken for ever (P04-2, P04-11) | The ordering is right. Id-less objects and cursor expiry are not handled. |
| 4 | 13 | Lookup: the list is complete and consistent; search lags about a minute | Low-medium | **Double charge** through `not_found` | Search can lag far longer in an outage. The clock-skew margin is 1 minute (P04-10). |
| 5 | 1 | Idempotency: 24 h, replays return the first result, 400 on other parameters, 409 concurrent | Low | **Double charge** | Matches the docs. The library sets its own key on every POST and ours overrides it (`_api_requestor.py:668-674`, checked). The docs say a stored 500 is replayed too: the resolver then sees `OutcomeUnknown` for 20 h, which is safe but the Fake does not model it. |
| 6 | 11 | Dispute statuses | **High** (`prevented` and `appeal_*` are in the pinned types) | Money counted twice or never closed (P04-8) | |
| 7 | 9 | ACH failure codes are Stripe's words | Medium | Wrong retry decision (P04-9) | Which field carries them is the doubt. |
| 8 | 3 | 5xx/409/drop may have charged; 429/400/401/403/404 did not | Low | Double charge or lost gift | Library mapping checked: 409 → `APIError`, handled by `status == 409`. |
| 9 | 2 | Off-session 402 carries `error.payment_intent`; `authentication_required` | Low | Wrong status | Documented. |
| 10 | 19 | Field names = library 17.1.0 / `2026-11-18.endive`, version not pinned | Medium over time | Shapes drift on upgrade (P04-18) | Fields checked: `failure_balance_transaction` (`_charge.py:2880`), `us_bank_account.mandate` (`_charge.py:2575`), `customer_creation`. |
| 11 | 7 | Fee on the expanded balance transaction; null while late; 0 when billed separately | Medium | Rate check and fee report wrong; visible as a mismatch | |
| 12 | 15 | Payout lines include the payout's own line; `arrival_date` at midnight UTC | Low-medium | Payout mismatch (visible, blocks sign-off) | |
| 13 | 6 | Checkout expansions, mandate location, one PI per session | Low-medium | Missing mandate, so later bank charges fail | |
| 14 | 5 | Set-up mode: create the customer first; no currency needed | Low | Checkout creation fails visibly | Recent API versions also allow `customer_creation` in setup mode; harmless. |
| 15 | 4 | Checkout payment-mode parameters, expiry from 30 min to 24 h | Low | Fails visibly | |
| 16 | 12 | Refund statuses; a refund carries `payment_intent` | Low | Refund unplaced (BadShape, retried) | |
| 17 | 10 | Card decline codes and brands | Low | Unmapped → OTHER | |
| 18 | 16 | Detaching an unattached method gives 400 | Low | Detach reported as an error | |
| 19 | 17 | Signature scheme and tolerance | Very low | Webhooks refused | Cross-checked against the library's own `WebhookSignature` in a test. |

## Webhook signature verification: what held

Raw bytes are used (`signature.py:201-203`). The comparison uses `hmac.compare_digest` over every
candidate (`:259-264`). There is a ±5 min tolerance against the injected clock, with future timestamps
refused too (R1 is caught). An empty secret refuses everything. There is no bypass. A header sent twice
under different spellings is refused, but no test covers that (R2). Several `v1` entries are accepted
(R3 is caught). Unicode digits in `t=` are accepted by `isdigit()`, but the MAC is computed over the
canonical ASCII form, so this cannot help a forger.

## Idempotency: what held

Our key is sent on charges and checkouts, and the library's random key is overridden. The `-customer`
key for set-up customers is deterministic. A replay that gets 409 or `idempotency_error` is
`OutcomeUnknown` for charges. Library retries are off. The weak points are P04-7, P04-13 and P04-15.

## For the integrator

P04 needs from others:
- **P10**: accept `provider.key_opened` as written, or P04 changes its data keys (P04-3), and accept a
  SYSTEM actor with label `providers`.
- **P02**: `seal`/`open_sealed` with purposes `PROVIDER_API_KEY` and `PROVIDER_WEBHOOK_SIGNING_KEY`
  (signatures match `vault/sealing.py`). Rotation (`reseal_all`) must cover `provider_accounts.key_sealed`
  and `webhook_secret_sealed`; this review did not verify that.
- **App start-up (I1)**: set the `stripe` logger to WARNING (P04-5), and pass no `FakeProviderRegistry`
  in production.
- **P06 or I1**: run a scheduled re-probe and a re-probe at start-up (P04-6).
- **P06**: pass `created_after` with a wide margin until P04-10 is fixed. Treat `OutcomeUnknown` from a
  replay as "still unknown". Do not assume the Fake's quick resolution of a 5xx.
- **P07**: be ready for `OTHER` events with no object id (after P04-2). Reset a stale cursor (P04-11).
  Reuse one `BoundProvider` per request (one audit row per webhook otherwise). Accept that a checkout's
  PI can read FAILED and later SUCCEEDED (a giver retrying on the page). Fix the dispute booking with
  P04-8.
- **P05**: always pass `expires_at` (it does). Do not treat a set-up method as verified (hand-back 3.4).
  Compare `CheckoutResult.amount_cents` with the gift.
- **P08**: the payout line categories in hand-back §4. `fee_billed_separately` is inferred from fee 0.

Others need from P04: fixes P04-1 to P04-5 before the live-sandbox pass, and a Fake scenario for the
P04-1 shape and for id-less events.

## What held up

- No method on any class moves money. The probe's requests use fixed made-up ids
  (`*_giving_capability_probe`) or empty parameters and cannot move money even with full permissions.
  Unknown, 5xx, 401, 409 and connection answers fail closed (R4, R5 caught). Fail-closed when the
  account id is unknown.
- Key checks: `sk_` and `pk_` are refused at add, at open and in the `StripeProvider` constructor. The
  key must fullmatch its shape and match the account's mode. The DB `CHECK`s agree with
  `Capabilities.is_usable` plus mode.
- `charge_saved` classification: 402 → result; 5xx/409/drop/unreadable 200 → `OutcomeUnknown`;
  everything else → `ProviderError`. `from None` keeps library messages out of tracebacks. Ids placed in
  URL paths are checked (`_ref`), and search terms cannot be injected.
- Returned values never carry `billing_details` or `customer_details`. Pagination has loop guards. Every
  money field is typed and checked to be non-negative.
- The hand-back's removal table reproduced where re-run. Its claims of no `CONTRACT GAP` and no
  `pragma: no cover` are true.

Hand-back inaccuracies: §4 says "`cannot_tell` for any error", but that is not so for `InvalidInput`
(P04-14). "Reads named fields only, so no name or email can come out" holds for return values only, not
for logs (P04-5). The integration test's "audit" proof uses a stand-in that accepts what P10 refuses
(P04-3).
