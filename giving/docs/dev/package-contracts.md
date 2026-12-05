# Package contracts: who builds what, who calls what, who must never

Decision D25 (`docs/giving/BUILD.md` section 1; note `docs/adr/0022-cross-package-contracts.md`).
Every function one package calls on another is a typed `Protocol` in
`src/giving/contracts/`, with its rules in the docstring. Builders code against those
Protocols and use stubs of them in their own tests until the other package is merged.
**If a contract is wrong, stop and report it; do not work round it** (BUILD.md 2.1 rule 2).

Three rules hold for every package:

1. Church data is touched only inside `tenant_tx(pool, tenant_id)`; the few global tables
   only inside `service_tx(pool)`. Nothing outside `giving.db` sets `app.tenant_id`.
2. A table has **one writer**, named below. Everyone else reads it, or calls its writer.
3. Times come from the injected `Clock`; money is `Cents`; reasons are codes
   (`contracts.reasons`); names, emails and free words are stored only sealed.

## Shared responsibilities, decided once

| Question | Answer | Where it is written |
|---|---|---|
| Who creates the processor customer? | The provider, inside `create_checkout` (Stripe: `customer_creation="always"`, or customer first in set-up mode). P05 stores `CheckoutResult.customer_ref` with `GiversApi.set_customer_ref`. | `contracts.provider.CheckoutRequest` |
| Who writes `gift_events`? | Only P03, inside `LedgerApi.move_gift` (and `create_gift` for the first event). The database refuses a gift whose status does not match its latest event at commit. | `contracts.ledger.LedgerApi.move_gift` |
| Who sets `effective_date`? | P03, in `move_gift` to `succeeded`, with `effective_date_for(method, payment created, succeeded, church zone)`. | `contracts.ledger.effective_date_for` |
| How does the scheduler (or anyone) ask notify to send? | `enqueue_email(conn, kind=..., recipient=..., params=..., vault=..., at=...)` in the same transaction as the change. Never a direct outbox write. | `contracts.email.EnqueueEmail` |
| How does a webhook find its church? | From its address: `/hooks/<tenant uuid>/<provider_account uuid>`; `tenant_tx` for that id directly; the named account's own secret, whatever its status. | `contracts.webhooks` |
| How does checkout record the authorization? | `LedgerApi.record_authorization` with the exact text rendered (sealed, hashed, versioned), for the schedule; the method is attached once when known. | `contracts.ledger`, `contracts.scheduler.SchedulerApi` (the set-up order) |
| In what order is a recurring gift set up? | Pending schedule, then (if now) the first gift with `due_date = start_date`, then the hosted page, then method, authorization, `activate_schedule`. | `contracts.scheduler.SchedulerApi` docstring; decision D28 |
| Where does time-zone conversion for due dates live? | "Today" is `core.clock.local_date(clock.now(), settings.time_zone)`; after that the calendar rule (`DueDates`) works on dates only. | `contracts.scheduler.DueDates` |
| Which fee rate does cover-the-fee use? | `fee_rate_for(method, funding, settings.fee_rates, rate_check)`: the nonprofit card rate only once verified. One method per covering checkout. | `contracts.settings` |
| What happens to a charge with no answer? | `unknown`; the resolver replays the identical request within 20 hours, then looks up by attempt id; "not found" means never sent only after the window. | `contracts.provider.resolver_action`, `resolve_lookup`; decision D32 |
| Pagination? | Keyset `(created_at, id)`, newest first, opaque cursor, at most 200. | `contracts.common` |
| What identifies a principal in a session? | Cookie token; `sessions.token_hash = sha256(token)` with church, kind and giver or user id; roles read from `user_roles` each request. | `contracts.auth` |
| Who may open a giver's name and email? | P02's `read_identity`, only with an allowing `Decision` that redacts neither; P11 sends with a `SYSTEM` decision for `SEND_MESSAGE`. | `contracts.givers`, `contracts.authz` |
| One worker at a time? | Advisory locks named in `contracts.scheduler.LockName`, plus one running `scheduler_runs` row per church. | `contracts.scheduler` |

## The packages

### P01 Churches and settings (`tenancy/`)

- **Implements:** `contracts.tenancy.TenancyApi`.
- **Only writer of:** `tenant_settings`, `service_switches`; the only caller of the database
  functions `create_tenant` and `set_tenant_status`.
- **May call:** `contracts.settings` types; `authz` (`decide`) and `audit` through their
  contracts; `ProviderAccountsApi` for the settings screen's processor step.
- **Must never:** write `tenants` directly; store a setting that has not passed its type's
  `from_json`; offer a way to lower the small-group floor (3); let a church activate itself
  without the database's check.

### P02 Key vault and givers (`vault/`, `givers/`)

- **Implements:** `KeyVault` (`LocalKeyVault`, including `service_mac`), `seal`,
  `open_sealed`, `blind_index`; `contracts.givers.GiversApi`.
- **Only writer of:** `tenant_keys`, `givers`, `payment_methods`.
- **May call:** nothing outside `contracts` and `core`.
- **Must never:** return or log a key, a name or an email; open identity without a
  `Decision`; store a bank's name unsealed.

### P03 Ledger (`ledger/`)

- **Implements:** `contracts.ledger.LedgerApi`.
- **Only writer of:** `funds`, `gifts`, `gift_attempts`, `gift_events`, `adjustments`,
  `authorizations`, `unmatched_payments`.
- **May call:** `effective_date_for`; `KeyVault`/`seal` for authorization text.
- **Must never:** change a gift's status except in `move_gift`; edit a gift for a refund
  (that is an adjustment); start an attempt while one is open.

### P04 Providers (`providers/`)

- **Implements:** `PaymentProvider` (`FakeProvider`, `StripeProvider`),
  `contracts.fake_provider.FakeProviderControl` on `FakeProvider`, `ProviderFactory`,
  `ProviderAccountsApi`.
- **Only writer of:** `provider_accounts` (except the two catch-up columns, which P07
  moves); plus the audit entry `provider.key_opened` through `audit`.
- **May call:** `KeyVault`/`open_sealed` (the only package that opens processor keys).
- **Must never:** add a method that refunds, pays out, transfers or edits a bank account;
  accept an `sk_` key; copy a name or email out of a processor object; leave a payment
  without its `giving_attempt` metadata.

### P05 Checkout (`checkout/`)

- **Implements:** `contracts.checkout.CheckoutApi`.
- **Only writer of:** nothing directly; it calls the owners.
- **May call:** `TenancyApi.require_giving_enabled`, `get_settings`; `GiversApi`;
  `LedgerApi` (gift, attempt, authorization, unmatched payment); `SchedulerApi`
  (pending schedule, activate, cancel); `ReconcileApi.get_rate_check`;
  `ProviderFactory.provider_for`; `enqueue_email`; `RateLimiter`.
- **Must never:** trust the return URL; offer two methods on a checkout that covers the
  fee; use a rate other than `fee_rate_for`'s; store the authorization text unsealed.

### P06 Scheduler (`scheduler/`)

- **Implements:** `contracts.scheduler.SchedulerApi` and `DueDates`.
- **Only writer of:** `schedules`, `scheduler_runs`.
- **May call:** `TenancyApi.require_giving_enabled(recurring=True)`; `LedgerApi`;
  `GiversApi` (method status); `ProviderFactory`; `resolver_action`/`resolve_lookup`;
  `enqueue_email`.
- **Must never:** charge without the attempt row first; retry an `unknown` attempt with a
  new key; replay after the window; charge a `pending_setup` schedule; catch up missed
  dates.

### P07 Webhooks (`webhooks/`)

- **Implements:** `contracts.webhooks.WebhookApi`.
- **Only writer of:** `provider_events`, and `provider_accounts.events_cursor` /
  `events_caught_up_at`.
- **May call:** `ProviderFactory.provider_for_account`; `CheckoutApi.complete_checkout`;
  `LedgerApi`; `GiversApi`; `ReconcileApi.observe_payment_fee`; `enqueue_email`.
- **Must never:** store or log a body; trust an object's state from the message instead of
  fetching it; resolve the church from anything but the address.

### P08 Deposits and checks (`reconcile/`)

- **Implements:** `contracts.reconcile.ReconcileApi`.
- **Only writer of:** `payouts`, `payout_lines`, `month_signoffs`, `rate_check` (after
  `create_tenant` made its row).
- **May call:** `ProviderFactory`; `LedgerApi` (read); `fee_rate_for`; `enqueue_email`.
- **Must never:** read a zero fee as free; change a signed month (the database refuses);
  mark the rate verified without two clean matches.

### P09 Sign-in (`auth/`)

- **Implements:** `contracts.auth.AuthApi`, `contracts.ratelimit.RateLimiter`.
- **Only writer of:** `users` (not roles), `login_tokens`, `sessions`, `rate_buckets`,
  `rate_buckets_global`.
- **May call:** `GiversApi.find_by_email`; `KeyVault`; `enqueue_email`.
- **Must never:** store a token or TOTP secret unhashed/unsealed; accept a TOTP step not
  greater than `totp_last_step`; answer differently for a known and an unknown email.

### P10 Who may see what, and the record (`authz/`, `audit/`)

- **Implements:** `DecideFunction` (`authz.decide`), `contracts.authz.RolesApi`,
  `AuditFunction` (`audit.audit`), the chain verifier and export.
- **Only writer of:** `user_roles`, `audit_log`.
- **May call:** `KeyVault`/`seal` (reason notes).
- **Must never:** allow `SEND_MESSAGE` to anyone but a system principal; let anyone grant
  themselves steward; write a name, email or sentence into the log in plain text.

### P11 Messages and statements (`notify/`)

- **Implements:** `contracts.email.EnqueueEmail`, `EmailSender` (outbox and console),
  templates, receipts, statements.
- **Only writer of:** `outbox_emails`, `statements`.
- **May call:** `GiversApi.read_identity` with a `SEND_MESSAGE` decision; `LedgerApi`
  (`statement_lines`, `get_gift`, `authorization_text`); `TenancyApi.get_profile`.
- **Must never:** send twice (de-duplication key); keep a sign-in token after sending;
  render a receipt before the church profile is complete.

### I1 Web and operations (`web/`, `ops/`)

- **Implements:** the FastAPI app, middleware, routes, templates, the command line.
- **Only writer of:** nothing directly.
- **May call:** every `*Api` above; `TenancyApi.tenant_by_slug` to resolve the church from
  the address; `AuthApi.principal_for`; `decide` before showing anything.
- **Must never:** make its own privacy decision; put a church id from a form into a query;
  reach the database except through the packages.

### I2 End-to-end and separation tests (`tests/`)

- **Implements:** tests only.
- **May call:** everything, through the app and `FakeProviderControl`.
- **Must never:** call the network; use real-looking data; skip a database test.
