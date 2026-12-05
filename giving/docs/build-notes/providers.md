# P04 Providers: hand-back note

Builder: one Claude Opus session, 2026-12-05, Phase 1, on branch
`worktree-agent-aa7f4ad778c32a5a5` (not pushed; no pull request). Package `giving.providers`.

The worktree was created from `main` (no `giving/` folder). With no work of its own on the
branch, it was moved to the Phase 1 base `77ed73f` (`git reset --hard 77ed73f`, which is a
fast-forward position: `main` is an ancestor) before anything was built. Nothing outside this
worktree was read from or written to.

## 1. What was built

| File | What it is |
|---|---|
| `src/giving/providers/__init__.py` | Package map. |
| `providers/keys.py` | `check_api_key` (only `rk_` of the account's mode, full-string shape, never quoted back) and `check_webhook_secret`. |
| `providers/signature.py` | Stripe-Signature signing and verifying on the exact raw body, against the injected clock (5 minutes either way), constant-time, several `v1` entries allowed, no bypass. |
| `providers/events.py` | A verified body read into a `ProviderEvent` (ids only), with the object-kind mapping below; refuses malformed bodies and the other mode. |
| `providers/_json.py` | Typed reading of processor JSON; a bad shape is `BadShape` (a `ProviderError`). |
| `providers/stripe_shapes.py` | Stripe objects read into the contract types: checkout, payment (fee, card, return after success), payment method, refund, dispute, payout, payout line; decline and bank-return code maps. Reads named fields only, so no name or email can come out. |
| `providers/stripe_api.py` | The one place that calls the pinned `stripe` library (`StripeClient.raw_request`, library retries off, 30 s timeout); every library error becomes an `ApiFailure` of a known kind that carries codes only. |
| `providers/probe.py` | The capability probe: each money-moving power tried with a harmless request; only a 403 proves it absent; fail closed. |
| `providers/stripe_provider.py` | `StripeProvider`: the whole `PaymentProvider` interface, and the failure table in its docstring (what is `OutcomeUnknown`, `ProviderUnavailable`, `ProviderError`). |
| `providers/fake.py` | `FakeProvider`: `PaymentProvider` + `FakeProviderControl`, every scenario in the vocabulary, Stripe-like idempotency, signed Stripe-shaped events, fees and payouts. |
| `providers/factory.py` | `DefaultProviderFactory` (opens keys, audits `provider.key_opened`, re-checks the key, builds Stripe or fake) and `FakeProviderRegistry`. |
| `providers/accounts.py` | `ProviderAccounts` (`ProviderAccountsApi`): add (sealed, pending), probe and activate, disable. |
| `tests/unit/providers/stub_http.py` | A stub `stripe.HTTPClient`: the library's real encoding and error parsing run, the network does not. |
| `tests/unit/providers/stripe_fixtures.py` | Hand-written Stripe shapes (with fake names and emails in fields we must ignore). |
| `tests/unit/providers/test_providers_*.py` | keys (incl. Hypothesis), signature (incl. Hypothesis and a cross-check with the library), events, stripe (149 cases), probe, stripe_fields (field names against the library's types; fixture secret guard), interface (no money-moving method), fake (every scenario). |
| `tests/integration/providers/test_providers_accounts.py` | Accounts and factory against the real schema as `giving_app`, with in-test stand-ins for P02's seal/open and P10's audit writer. |

## 2. What was not built, and why

- **Recorded Stripe conversations and the nightly test-mode run** (ENGINEERING-STANDARDS 4): no
  network and no Stripe account. The fixtures are hand-written; section 8 lists every
  assumption for the live-sandbox pass.
- **A second, read-only key** (PLAN 1.3 key 2): D36 says one key per account.
- **Micro-deposit verification** of bank accounts (`PaymentMethodState.verified = False`):
  neither the contract's Fake vocabulary nor the Stripe objects we read carry it (see 3.4).
- **Storing the Stripe account id** (`provider_accounts.account_ref`): the probe learns it but
  `ProviderAccountsApi` has no place in its flow to say so; the column stays NULL (see 3.6).
- **The `charge.updated` fee report path for fees billed separately**: `fee_billed_separately`
  is set from a zero fee; the fees report (PLAN 3.2, "a few days later") is P08's and needs
  Stripe's Report Runs, which the interface does not have.

## 3. Contract problems

1. **`ProviderAccountsApi` does not name the church.** `add_account`, `probe_and_activate`
   and `disable_account` take the transaction but not the church's id, which sealing and
   `provider_for_account` need. I read it from the one `tenants` row a church's transaction
   can see (D31) and refuse a transaction that sees any other number of rows
   (`accounts.church_of`). Works, and is tested, but a `tenant_id` parameter would be plainer.
2. **Who is the actor of `provider.key_opened`?** `ProviderFactory.provider_for` takes no
   principal. I audit as `Principal(kind=SYSTEM, tenant_id=<church>, label="providers")`,
   action `provider.key_opened`, subject `("provider_account", <id>)`, data
   `{"processor": ..., "mode": ...}`. **P10's allow-list of data keys per action must accept
   this**, and its writer must accept a SYSTEM actor. One entry per call: P07 calling
   `provider_for_account` per webhook writes one audit row per webhook; the integrator may want
   P07 to reuse one bound provider per request.
3. **The Fake vocabulary has no way to script** a failing `create_checkout`, a failing or
   partial `find_payment_for_attempt` (the Fake says `cannot_tell` only when two payments carry
   one attempt), an unverified bank account, or an expired key (401). Tests that need these
   should use a stub of `PaymentProvider`; adding them is a contract change.
4. **Bank verification and mandates.** `PaymentMethodState.mandate_ref` and `verified` have no
   source in a Stripe PaymentMethod object: `fetch_event_object` for a payment method returns
   `mandate_ref=None`, `verified=True`. The mandate is reported by `fetch_checkout`
   (`CheckoutResult.mandate_ref`, from the SetupIntent or the charge). A set-up session whose
   bank account still awaits micro-deposits would read as `complete` with a method; P05 must
   not treat that method as verified until a later event says so. Needs a contract decision.
5. **`provider_accounts.credential_version`** is not explained anywhere; I write 1 for a new
   account (one key per account, D36; replacing a key means a new account).
6. **`account_ref`** is never supplied by the contract (see 2).
7. Not a problem, a reading: `PaymentState.returned_after_success` keeps `status = succeeded`
   with the flag set and a failure code, as its docstring implies.

No frozen file was edited. No `# CONTRACT GAP:` code was needed.

## 4. Assumptions other packages must share

- **Metadata:** every PaymentIntent we create carries `metadata[giving_reference]` (gift id)
  and `metadata[giving_attempt]` (attempt id); a Checkout Session carries both in its own
  metadata and in `payment_intent_data.metadata`; set-up sessions carry `giving_reference`
  (schedule id) and `client_reference_id`.
- **Event to object mapping (P07):** `checkout.session.*` is CHECKOUT;
  `payment_intent.*` is PAYMENT; **any other `charge.*` event is PAYMENT with the charge's
  `payment_intent` as `object_ref`** (`charge.updated` for a late fee, `charge.refunded`,
  `charge.failed` for a bank return), or OTHER if it has none; `charge.dispute.*` is
  DISPUTE; `charge.refund.*` and `refund.*` are REFUND; `payment_method.*` and `mandate.*`
  (by its `payment_method`) are PAYMENT_METHOD; `payout.*` is PAYOUT; everything else OTHER.
- **`verify_webhook` refuses an event of the other mode** (a test event at a live account).
- **`find_payment_for_attempt`** returns `cannot_tell` for any error, any malformed answer, and
  for two payments carrying one attempt.
- **`StripeProvider` raises `OutcomeUnknown` only from `charge_saved`**, for: no answer,
  5xx, 409/idempotency errors, an unreadable 200, or an error kind the library adds later.
  Everything else is `ProviderError` (nothing happened) or `ProviderUnavailable` (no answer to
  a read, or 429).
- **Payout lines (P08):** Stripe's `reporting_category` maps `charge`→CHARGE,
  `refund`/`refund_failure`→REFUND (a failed refund is a positive REFUND line),
  `dispute`→DISPUTE, `dispute_reversal`→DISPUTE_REVERSAL, `charge_failure`→RETURN,
  `fee`→FEE, `payout`/`payout_reversal`→PAYOUT, `other_adjustment`/`partial_capture_reversal`→
  ADJUSTMENT, else OTHER. The payout's own balance line is included (category PAYOUT, net =
  minus the payout), so a payout's lines sum to zero. A CHARGE line with fee 0 is
  `fee_billed_separately`.
- **FakeProvider behaviour tests may rely on** (module docstring has the full list):
  - an empty script queue means `succeed`; **`succeed` with a bank account is processing,
    then succeeded after `settle_after`**; a set-up page consumes no script;
  - `requires_action` needs a card; `bank_*` and `succeeds_then_returned` need a bank;
    `unavailable`, `timeout_*`, `slow_answer` cannot script a page (`InvalidInput`);
  - idempotency keys are kept exactly 24 hours; a replay after that **charges again**; the same
    key with a different request is `ProviderError`; a key whose slow first request is still
    running answers `OutcomeUnknown`; `timeout_no_charge` and `unavailable` keep no key, so the
    replay consumes the **next** script;
  - a declined card on a page leaves it open and the retry reuses the same payment;
    `pay_twice` makes a second completed session and payment with the same gift and attempt;
  - payment methods never seen are adopted for the named customer; a detached one, another
    customer's, another kind or another mandate is refused like Stripe's 400;
  - fees: card 2.9% + 30 cents, bank 0.8% capped at $5.00 (constructor `card_rate`,
    `bank_rate`); dispute fee $15.00 on the DISPUTE line; `fee_late` sets the fee `delay`
    later with `charge.updated`; `fee_billed_separately` reports 0 and the flag;
    `add_payout(fees_billed_separately=True)` adds one FEE line for those fees;
  - payouts arrive two days later (`payout.created`, then `payout.paid` once the clock passes
    the arrival date and `advance()` runs); `add_payout` with nothing to pay is `Conflict`;
  - events are Stripe-shaped bodies with ids only (fetch the object), signed when taken with
    `take_events` (so holding them past five minutes makes them stale); `SHUFFLED` is a fixed
    order for a given seed and count; every event stays in `list_events_since`;
  - disputes: `charge.dispute.created` and `.funds_withdrawn` after `delay`, closed after
    another `delay` (`funds_reinstated` if won); refunds after `delay` (`charge.refunded`,
    `refund.created`), failing after another `delay` (`refund.failed`); returns after `delay`
    once settled (`charge.failed`, INSUFFICIENT_FUNDS / R01).

## 5. The proofs

Each protection below was removed in a scratch copy of `giving/` (one textual change) and its
tests run; every one **failed** as it should. Script: `remove.py` in the session scratchpad
(copy, replace, run).

| Protection removed | Test that then failed |
|---|---|
| key shape `fullmatch` → `match` (a trailing newline let through) | `test_anything_else_is_refused` |
| key mode check | `test_providers_keys.py` |
| all key checks (kind, shape, mode) | `test_providers_keys.py` |
| webhook secret shape check | `test_a_malformed_webhook_secret_is_refused` |
| signature timestamp tolerance | `test_a_stale_or_future_signature_is_refused` |
| signature comparison | `test_a_signature_made_with_another_secret_is_refused` |
| refusal when the account has no secret | `test_an_account_without_a_secret_accepts_nothing` |
| event mode check | `test_an_event_from_the_other_mode_is_refused` |
| no-answer charge reported as a known failure | `test_a_charge_without_a_trustworthy_answer_is_outcome_unknown` |
| unreadable 200 to a charge treated as an error | same |
| library error chained into our error (`from failure`) | `test_a_charge_refused_before_it_ran_is_a_known_failure` |
| two payments for one attempt read as found | `test_any_doubt_is_cannot_tell` |
| search-query injection guard | `test_a_search_term_cannot_be_injected` |
| processor reference in a URL path guard | `test_a_reference_cannot_change_the_address` |
| `StripeProvider` key-kind refusal | `test_it_refuses_any_key_but_a_restricted_one` |
| probe: unknown account read as "cannot edit bank" | `test_without_the_account_the_bank_power_cannot_be_disproved` |
| probe: 404 no longer proves a power | `test_getting_past_the_permission_check_proves_the_power` |
| probe: unclear answer read as "no power" | `test_an_answer_that_proves_nothing_stops_the_probe` |
| bank return after success not recognised | `test_a_bank_debit_returned_after_success_stays_succeeded_and_is_flagged` |
| a zero fee read as free | `test_a_late_fee_is_unknown_and_a_zero_fee_is_never_free` |
| another currency accepted | `test_a_payment_in_a_shape_we_do_not_know_is_refused` |
| Fake: idempotency keys kept for ever | `test_a_key_is_forgotten_after_a_day_and_a_late_replay_charges_twice` |
| Fake: same key, different request accepted | `test_a_replay_with_other_parameters_is_refused` |
| Fake: method charged for another customer | `test_a_method_the_fake_never_saw_is_adopted_for_the_customer` |
| Fake: slow answer's key not held while running | `test_a_slow_answer_lands_later_and_a_replay_meanwhile_is_still_unknown` |
| accounts: unusable account activated | `test_an_account_whose_key_can_move_money_stays_pending` (the database CHECK also refuses) |
| accounts: mode mismatch activated | `test_an_account_that_cannot_take_gifts_or_is_of_the_wrong_mode_stays_pending` |
| accounts: `add_account` without the key check | `test_an_unsafe_or_mismatched_key_is_never_stored` |
| accounts: church taken from any transaction | `test_accounts_are_managed_only_inside_one_churchs_transaction` |
| accounts: probing a non-pending account | `test_only_a_pending_account_is_probed` |
| factory: key opened without an audit entry | `test_a_safe_account_is_probed_activated_and_the_opening_logged` |
| factory: key not re-checked when opened | `test_a_key_that_slipped_into_the_database_is_refused_when_opened` (`rk_live_` case; `sk_`/`pk_` are also stopped by `StripeProvider`) |
| factory: church filter dropped (row security alone) | `test_a_church_id_that_is_not_the_transactions_finds_nothing` (first run: the existing test still passed, so this test was added in `3d76d17`) |
| factory: fake accounts without a registry | `test_without_a_registry_fake_accounts_are_refused` |

Not proved by removal, but tested: no money-moving method on either provider, the factory or
the accounts API (`test_providers_interface.py`); no name or email copied out of any Stripe
object (`everything_in` checks in `test_providers_stripe.py`); keys and secrets absent from
`repr` and error messages.

Order of work: the code and its tests were written together in each step rather than
strictly test-first; the removal experiments above are the evidence that each test guards
its protection.

## 6. Check results

`bash scripts/check.sh` at the last commit (fresh local PostgreSQL 16, Python 3.13.18):

```
== ruff check                     All checks passed!
== ruff format --check            162 files already formatted
== mypy --strict src              Success: no issues found in 58 source files
== bandit -q -r src               (no output)
== pip-audit                      No known vulnerabilities found
== pytest --cov --cov-branch      1222 passed
                                  TOTAL 3397 statements, 0 missed, 720 branches, 0 partial: 100%
== core/ and db/ alone            TOTAL 351 statements, 0 missed, 84 branches, 0 partial: 100%
All checks passed.
```

Package alone (`pytest tests/unit/providers tests/integration/providers --cov=src/giving/providers --cov-branch`):
396 passed, 1350 statements, 402 branches, 100% line and branch. No `# pragma: no cover` in
`src/giving/providers`. No new dependency.

Only the last commit was put through the full check; the intermediate commits were not each
re-run on their own.

## 7. For the integrator

Wiring at start-up (I1):

```python
from giving.providers.factory import DefaultProviderFactory, FakeProviderRegistry
from giving.providers.accounts import ProviderAccounts

factory = DefaultProviderFactory(
    vault=vault,  # P02 KeyVault
    open_sealed=open_sealed,  # P02 vault.open_sealed
    audit=audit,  # P10 audit.audit
    clock=clock,
    fakes=None,  # tests and development only: FakeProviderRegistry(clock)
)
accounts = ProviderAccounts(vault=vault, seal=seal, factory=factory)  # P02 vault.seal
```

- Production passes **no** registry, so a `fake` account raises `ConfigError` (the database
  already keeps fake accounts to test mode).
- Tests get the instance the program uses with `registry.get(tenant_id, account_id)` after
  the factory first served it, or create it up front with `registry.provider(...)` to script
  it (e.g. `set_capabilities`) before `probe_and_activate`.
- `StripeProvider` is built per call from the opened key with
  `LibraryStripeApi.for_key(key)` (requests, 30 s timeout, no library retries). Nothing is
  cached between calls, so a replaced key takes effect at once.
- P10 must accept the audit entry in 3.2. P02's `open_sealed` must accept the stored bytes
  `Sealed.decode(provider_accounts.key_sealed)` with purposes `PROVIDER_API_KEY` and
  `PROVIDER_WEBHOOK_SIGNING_KEY`, and `seal` is called with the same purposes.
- The stripe library reports platform details and `ai_agent` in its `User-Agent` and
  `X-Stripe-Client-User-Agent` headers (seen in the stub). Nothing personal, but the
  integrator may want to know.

## 8. Stripe behaviour assumed, not verified (for the live-sandbox pass)

Each needs a run against Stripe's real test mode with a restricted key built from the PLAN 1.3
checklist.

1. **Idempotency (D32):** keys are kept at least 24 hours; a replay with the same key and
   parameters returns the first result, **including a 402 decline**; a replay with other
   parameters is a 400 `idempotency_error`; a concurrent replay is a 409; a request that failed
   validation keeps no result. The library also adds its own `Idempotency-Key` to every POST
   (seen in the stub); ours replaces it on charges and checkouts.
2. **Off-session charges:** `POST /v1/payment_intents` with `confirm=true`,
   `off_session=true`, `payment_method_types[0]`, `mandate` (bank) answers 200 with
   `succeeded`/`processing`, or 402 `card_error` whose body carries `payment_intent` (status
   `requires_payment_method`, `last_payment_error`); authentication off-session is a 402 with
   `decline_code`/`code` `authentication_required`.
3. **A 5xx, a 409 and a dropped connection** may each have charged; a 429, 400, 401, 403 and 404
   never did.
4. **Checkout payment mode** accepts `customer_creation=always`, `payment_intent_data.metadata`,
   `payment_intent_data.setup_future_usage=off_session`, `payment_intent_data.description`,
   `line_items[].price_data.product_data.name`, `payment_method_types` with `us_bank_account`,
   and `expires_at` between 30 minutes and 24 hours ahead; the same idempotency key returns the
   same session.
5. **Checkout set-up mode** cannot create a customer (so we create one first with
   `POST /v1/customers`, metadata only) and accepts `setup_intent_data.metadata` and
   `.description` and `payment_method_types` without `currency`.
6. A completed Checkout Session expands `payment_intent.payment_method`,
   `payment_intent.latest_charge` and `setup_intent.payment_method`; the bank mandate is at
   `latest_charge.payment_method_details.us_bank_account.mandate` (payment mode) or
   `setup_intent.mandate` (set-up mode). A Checkout Session keeps **one** PaymentIntent across
   the giver's retries.
7. **The fee:** `latest_charge.balance_transaction` (expanded) holds the fee; it is NULL while the
   fee is late, and `charge.updated` is sent when it arrives; with fees billed separately the
   fee reads 0.
8. **A bank debit returned after success:** the charge gets a `failure_balance_transaction` and
   `failure_code`, the PaymentIntent leaves `succeeded`, and `charge.failed` is sent; its
   balance line has `reporting_category = charge_failure`.
9. **ACH failure codes** arrive as Stripe's words (`insufficient_funds`, `account_closed`,
   `no_account`, `invalid_account_number`, `debit_not_authorized`, `bank_account_restricted`,
   `account_frozen`); NACHA `R..` codes are mapped too in case they appear.
10. **Card decline codes** are as on Stripe's "Decline codes" page; brands as `card.brand`
    (`visa`, `mastercard`, `amex`, `discover`, `diners`, `jcb`, `unionpay`, others → OTHER);
    `prepaid` funding → UNKNOWN.
11. **Dispute statuses:** `won` and `warning_closed` are won, `lost` is lost, the rest open; the
    dispute and its PaymentIntent are linked by `payment_intent`.
12. **Refund statuses**, including `requires_action` read as pending; a refund carries
    `payment_intent`.
13. **Lookup by attempt:** `GET /v1/payment_intents?customer=&created[gte]=` is complete and
    strongly consistent; `GET /v1/payment_intents/search` with
    `metadata['giving_attempt']:'<id>' AND created>=<ts>` works for our attempt ids (UUIDs) and
    may lag about a minute; search pages with `next_page`.
14. **Events list:** newest first; `ending_before=<id>` returns the page just newer than the
    cursor, newest first; `starting_after` pages backwards; events are kept 30 days; an unknown
    cursor is an error.
15. **Payouts:** `GET /v1/payouts?arrival_date[gte]=` (midnight UTC of the day) and
    `arrival_date` as midnight UTC; `GET /v1/balance_transactions?payout=<id>&expand[]=data.source`
    lists every line of an automatic payout **including the payout's own line**; the
    `reporting_category` values in section 4; `source` expands to the charge, refund, dispute
    or payout, each carrying `payment_intent` where relevant.
16. **Detach:** detaching a method with no customer is a 400 `invalid_request_error`, and the
    method then reads `customer: null`.
17. **Webhook signatures:** `Stripe-Signature: t=..,v1=..` over `"<t>." + raw body`, HMAC-SHA256
    with the endpoint secret, several `v1` while a secret rolls; five-minute tolerance.
18. **The probe** (D12; PLAN 1.3 notes the refund permission row could not be read):
    - a restricted key without a permission gets **403** before Stripe looks at the object or
      the parameters;
    - with the permission, `POST /v1/refunds` for a made-up `payment_intent`,
      `POST /v1/payouts/<made-up>/cancel`, `POST /v1/transfers/<made-up>` and
      `POST /v1/accounts/<own>/external_accounts/<made-up>` answer 400 or 404, never 403,
      and none can do harm;
    - `POST /v1/payment_intents` and `POST /v1/checkout/sessions` with no parameters answer 400
      (missing parameter) when permitted;
    - the account id comes from `GET /v1/account`, or else from the 403 message, which names
      `acct_...` (if neither, the bank power is reported present and the account stays pending:
      this would block every real key if the message does not name the account);
    - payout cancellation is the right test of payout power, and external-account update the
      right test of bank editing (an account update with `external_account` is another route
      to the bank, covered only by the same permission if Stripe groups them).
19. **Field names** were checked against `stripe==17.1.0`'s type definitions (API version
    `2026-11-18.endive`, the library default, not pinned separately); their **behaviour** was not.
