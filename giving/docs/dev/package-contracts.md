# Package contracts: who builds what, who calls what, who must never

Decisions D25 (`docs/giving/BUILD.md` section 1; note `docs/adr/0022-cross-package-contracts.md`)
and D38-D46 (the decisions after the Phase 1 reviews, `build-notes/DECISIONS-AFTER-REVIEW.md`).
Every function one package calls on another is a typed `Protocol` in `src/giving/contracts/`,
with its rules in the docstring. **The docstring is the rule.** If a contract is wrong, stop
and report it; do not work round it (BUILD.md 2.1 rule 2).

Rules for every package:

1. Church data is touched only inside `tenant_tx(pool, tenant_id)`; the few global tables
   only inside `service_tx(pool)`. Nothing outside `giving.db` sets `app.tenant_id`.
2. A table has **one writer**, named below. Everyone else reads it, or calls its writer.
   The exceptions are written by the database itself: `audit_log` (only through
   `append_audit`) and `user_roles` (only through `role_grant`/`role_remove`), and
   `stuck_items`, whose one writer is the shared module `giving.db.stuck`.
3. Times come from the injected `Clock`; money is `Cents`; reasons are codes
   (`contracts.reasons`); names, emails and free words are stored only sealed.
4. R1-R7 (D38): nothing fails silently; one stuck item never blocks the rest; a double charge
   is worse than a missed gift; record the money first; no transaction open across a processor
   call; tests use the real neighbour (`tests/fixtures/real_stack.py`) or the strict
   stand-ins (`tests/fixtures/strict.py`); every protection has a test that fails without it.

## Ownership

| Table | Writer | Notes |
|---|---|---|
| `tenants` | database functions `create_tenant`, `set_tenant_status`, called only by P01 | a church moves itself only pending <-> active (0002) |
| `tenant_settings`, `service_switches` | P01 | |
| `tenant_keys` | P02 (and `add_first_church_keys`, called by P01's `create_church`) | guard trigger (0002) |
| `provider_accounts` | P04, except `events_cursor`/`events_caught_up_at` (P07) | |
| `funds`, `gifts`, `gift_attempts`, `gift_events`, `adjustments`, `authorizations`, `unmatched_payments` | P03 | |
| `givers`, `payment_methods` | P02 | |
| `schedules`, `scheduler_runs` | P06 | |
| `provider_events` | P07 | |
| `payouts`, `payout_lines`, `month_signoffs`, `rate_check`, `rate_check_payments`, `payout_status_changes` | P08 | |
| `users`, `login_tokens`, `sessions`, `rate_buckets`, `rate_buckets_global`, `sign_in_requests` | P09 | |
| `user_roles` | database functions `role_grant`, `role_remove`, called only by P10 | audit entry in the same statement |
| `audit_log` | database function `append_audit`, called by P10's writer | action names from `contracts.audit.AUDIT_ACTIONS` |
| `totals_snapshots`, `totals_snapshot_cells` | P10 | append-only |
| `outbox_emails`, `statements` | P11 | |
| `stuck_items` | `giving.db.stuck` (shared) | every package's loops |

## Shared responsibilities, decided once

| Question | Answer | Where it is written |
|---|---|---|
| Who creates the processor customer? | P05, once per giver, under `LockName.CUSTOMER`, **before** any hosted page (D39); the provider makes it, P05 stores it with `GiversApi.set_customer_ref`. | `contracts.checkout.CheckoutApi.start` |
| Who writes `gift_events`? | Only P03, inside `LedgerApi.move_gift`, `create_gift` and `settle_unknown`. | `contracts.ledger` |
| A gift's date? | The processor's time of success (`PaymentFacts.succeeded_at`); bank gifts by `effective_date_for`. | `contracts.ledger.PaymentFacts` |
| The amount taken? | Must equal the gift's total; otherwise an unmatched payment and an alert. | `move_gift` docstring |
| When is a payment unmatched? | Only once `succeeded`: duplicate (the gift has another `payment_ref`, any status), unknown reference, amount differs, gift cancelled, method kind differs. Alert subject = the returned id. | `LedgerApi.record_unmatched_payment` |
| How does anyone ask notify to send? | The one `notify.Outbox` object (an `EnqueueEmail`), in the same transaction as the change. | `contracts.email` |
| Who has no officer to alert? | The profile's contact address gets it, recorded. | `RecipientKind.OFFICERS` |
| How does a webhook find its church? | From its address `/hooks/<tenant uuid>/<account uuid>`; the signature is checked with `verifier_for_account` (no key opened, nothing audited) before anything else. | `contracts.webhooks`, `contracts.provider` |
| Late failures of a charge? | `SchedulerApi.record_failure`, the single owner of the rules. | `contracts.scheduler` |
| A charge with no answer? | Replay within 20 h; then look up 48 h either side of our clock; not found = `NEVER_CONFIRMED`, never retried automatically. | `contracts.provider.resolve_lookup` |
| Which days does the scheduler run? | Only today in the church's zone; at most 3 days late; retries expire 10 days after due. | `contracts.scheduler` |
| Totals? | Only `TotalsApi`, from published snapshots of the standard breakdown. | `contracts.authz.TotalsApi`; note 0035 |
| Deposits? | Only `DepositsApi`, by fund; lines for the steward only. | `contracts.authz.DepositsApi` |
| Who may open a giver's name? | P02's `read_identity`, only with a `Decision` minted by `authz` for that giver, checked by `require_decision_for`. | `contracts.givers`, `contracts.authz` |
| Audit action names? | Only those in `contracts.audit.AUDIT_ACTIONS`, with their keys. | `contracts.audit` |
| One worker at a time? | Advisory locks named only in `contracts.scheduler.LockName`, keys from `lock_text`/`lock_text_for_ref`, released explicitly. | `contracts.scheduler` |
| A job visiting churches? | `TenancyApi.churches_for_jobs(charging=...)`: the daily run visits active churches only; every other job also suspended and closed ones. | `contracts.tenancy` |
| Something keeps failing? | `giving.db.stuck.stuck_items.record_failure`; set aside after 5 tries and alert once. | `contracts.stuck` |
| Pagination? | Keyset `(created_at, id)`, newest first, opaque cursor, at most 200. | `contracts.common` |

## The packages

### P01 Churches and settings (`tenancy/`)

- **Implements:** `TenancyApi` (incl. `tenant_by_id`, `churches_for_jobs`), `ChurchAdmin`.
- **May call:** `contracts.settings`; `authz.decide`; `audit`; `ProviderAccountsApi`;
  `FirstChurchKeys` (P02); `add_first_church_keys`, `create_tenant`, `set_tenant_status`.
- **Must never:** write `tenants` directly; store a setting that has not passed its type's
  `from_json`; let a church do any status move but pending <-> active itself; activate a
  church without its keys and an active officer (the database refuses too).

### P02 Key vault and givers (`vault/`, `givers/`)

- **Implements:** `KeyVault` (`LocalKeyVault`), `seal`, `open_sealed`, `blind_index`,
  `blind_index_versioned`, `ensure_church_keys`, `first_church_keys`, rotation with every
  owner's `Resealer`/`Reindexer` (`contracts.vault`); `GiversApi` (incl.
  `payment_method_by_ref`).
- **May call:** nothing outside `contracts`, `core`, `db`.
- **Must never:** return or log a key, a name or an email; open identity without
  `require_decision_for` passing; store a bank's name unsealed.

### P03 Ledger (`ledger/`)

- **Implements:** `LedgerApi` (incl. `get_attempt`, `latest_attempt`, `settle_unknown`,
  `list_adjustments`, `breakdown`, `unsettled_gifts_in_year`).
- **May call:** `effective_date_for`; `seal`/`open_sealed` for authorization text.
- **Must never:** change a gift's status except in `move_gift`/`settle_unknown`; accept a
  payment of another amount, kind or reference; start an attempt while one is open or after one
  took money.

### P04 Providers (`providers/`)

- **Implements:** `PaymentProvider` (`FakeProvider`, `StripeProvider`), `FakeProviderControl`,
  `ProviderFactory` (incl. `verifier_for_account`, `accounts_to_visit`), `ProviderAccountsApi`
  (incl. `set_webhook_secret`, `reprobe`).
- **May call:** `open_sealed`, `seal` (the only package that opens processor keys); `audit`
  (`provider.key_opened`).
- **Must never:** add a method that moves money; accept an `sk_` key; call a key safe unless
  every `MoneyRoute` was refused with a permission error; copy a name or email out of a
  processor object or into a log (the `stripe` logger is fixed at WARNING).

### P05 Checkout (`checkout/`)

- **Implements:** `CheckoutApi`.
- **May call:** `TenancyApi`; `GiversApi`; `LedgerApi`; `SchedulerApi` (pending schedule,
  activate, cancel, `set_setup_checkout`); `ReconcileApi.get_rate_check`;
  `ProviderFactory.provider_for`/`provider_for_account`; `enqueue_email`; `stuck_items`.
- **Must never:** trust the return URL; hold a transaction open across `create_checkout`; let a
  refusal after money was taken undo the gift; offer two methods on a checkout that covers the
  fee; use a rate other than `fee_rate_for`'s; store authorization text other than what was
  shown; close an attempt as failed on a payment that is not final (a `failed` payment is
  canceled first, with no transaction open; one not shown canceled holds its attempt).
- **The return page** is `complete_from_return(tenant_id, *, reference, checkout_ref, at)`: it
  takes the church id, not a connection, and opens its own transactions (R5): a short one
  reads the gift or schedule and binds its account; then, with none open, the page, its payment
  (canceled first if it reads `failed`) and its method are fetched; then a new one takes the
  completion lock, looks again and records. `checkout_ref` from the address is a hint only.

### P06 Scheduler (`scheduler/`)

- **Implements:** `SchedulerApi` (incl. `change_schedule`, `record_failure`,
  `set_setup_checkout`) and `DueDates`.
- **May call:** `TenancyApi.require_giving_enabled(recurring=True)`; `LedgerApi`; `GiversApi`;
  `ProviderFactory`; `resolver_action`/`resolve_lookup`; `enqueue_email`; `stuck_items`.
- **Must never:** run for any day but today; charge without the attempt row committed first;
  retry an `unknown` attempt with a new key; retry a `NEVER_CONFIRMED` gift automatically;
  replay after the window; charge a `pending_setup` schedule or a suspended church; catch up
  missed dates.

### P07 Webhooks (`webhooks/`)

- **Implements:** `WebhookApi`.
- **May call:** `ProviderFactory.verifier_for_account`, `provider_for_account`,
  `accounts_to_visit`; `CheckoutApi.complete_checkout`; `LedgerApi`; `GiversApi`
  (incl. `payment_method_by_ref`); `SchedulerApi.record_failure`, `block_schedules_using`;
  `ReconcileApi.observe_payment_fee`; `TenancyApi.get_settings`; `enqueue_email`;
  `stuck_items`.
- **Must never:** store or log a body; open a key or write an audit row before the signature
  checked; trust an object's state from the message; keep retry rules of its own; let one
  event pin the cursor.

### P08 Deposits and checks (`reconcile/`)

- **Implements:** `ReconcileApi` (incl. `record_rate_applied`, `acknowledge_line`,
  `deposit_lines`).
- **May call:** `ProviderFactory` (`accounts_to_visit`, `provider_for_account`); `LedgerApi`
  (reads, `list_adjustments`); `TenancyApi.get_policy`; `fee_rate_for`; `enqueue_email`;
  `audit` (`payout.reopened`, `acknowledge_deposit_line`); `stuck_items`.
- **Must never:** read a zero fee as free; change a signed month (the database refuses); let a
  resolved unmatched payment explain more than one line of its own amount; mark the rate
  verified without two clean matches over 500 cents.

### P09 Sign-in (`auth/`)

- **Implements:** `AuthApi` (incl. `request_link`, `process_sign_in_requests`, `invite_user`,
  `disable_user`, `reset_authenticator`, `pending_user_for`, `purge_expired`, `reindexers`,
  `resealers`), `RateLimiter`.
- **May call:** `GiversApi.find_by_email`; `seal`, `open_sealed`, `blind_index_versioned`,
  `share_church_keys`; `enqueue_email`; `audit` (`sign_in.*`, `user.authenticator_reset`).
- **Must never:** store a token or TOTP secret unhashed or unsealed; accept a TOTP step not
  greater than `totp_last_step`; do different work for a known and an unknown email; keep a
  session token across code confirmation.

### P10 Who may see what, and the record (`authz/`, `audit/`)

- **Implements:** `DecideFunction` (`authz.decide`, the only caller of `mint_decision`),
  `RolesApi`, `TotalsApi`, `DepositsApi`, `AuditFunction` (`AuditWriter`), the chain verifier
  and export.
- **May call:** `seal` (reason notes); `LedgerApi.breakdown` and (fix round 2, C1)
  `LedgerApi.paid_breakdown` (totals count only money in pulled deposits); 
  `ReconcileApi.deposit_lines`; `role_grant`, `role_remove`, `append_audit`; `enqueue_email`
  (steward-grant alerts). Fix round 2 adds `Deposits.export_rows` (the church export's
  deposit splits, only where shown, under the export's own decision) and the policy setting
  `ChurchPolicy.totals_cadence` (`TotalsCadence`: `monthly` default, `per_deposit` needs a
  second officer, `PolicyChange.cadence_quickened`).
- **Must never:** allow `SEND_MESSAGE` to anyone but a system principal; let anyone grant
  themselves steward; show a total but from a published snapshot; let a read that shows a name
  or an individual amount happen before its audit entry has committed; write a name, email or
  sentence into the log in plain text.

### P11 Messages and statements (`notify/`)

- **Implements:** `EnqueueEmail` (`Outbox`), `EmailSender` (outbox and console), templates,
  `StatementsApi`, the weekly audit digest.
- **May call:** `GiversApi.read_identity` with a `SEND_MESSAGE` decision; `LedgerApi`
  (`statement_lines`, `get_gift`, `authorization_text`, `unsettled_gifts_in_year`);
  `TenancyApi.get_profile`, `get_policy`, `get_settings`; reads of `tenants`, `users`,
  `user_roles`, `schedules`, `login_tokens`, `givers`, `audit_log`; `stuck_items`.
- **Must never:** send twice (de-duplication key); keep a sign-in token after sending; send a
  stale statement; drop an officer alert.

### I1 Web and operations (`web/`, `ops/`)

- **May call:** every `*Api` above; `TenancyApi.tenant_by_slug`/`tenant_by_id`;
  `AuthApi.principal_for`; `decide` before showing anything. The screens' lists come from
  their owners' read methods (join note item 7): `SchedulerApi.schedules_for_giver`,
  `ReconcileApi.list_payouts`/`lines_to_explain`/`changes_to_explain`,
  `ProviderAccountsApi.account_statuses`, `RolesApi.church_users`, `LedgerApi.
  fund_has_live_schedules`, and `AuthApi.user_names` (only for a `MANAGE_USERS` decision,
  which `Guard.require` audits as `manage_users` `listed` first).
  The remaining screens (`build-notes/screens.md`) add: `ChurchAdmin.propose_policy`/
  `approve_policy`/`withdraw_policy`/`pending_policy` (the second officer; since fix round 2
  (C4) proposals live in `policy_proposals`, written only by the database functions
  `policy_propose`/`policy_decide`, which also write the `policy.*` entries), `Scheduler.settle_items`/`settle` (an officer asks the processor about
  an unknown or held attempt; reads only, no transaction open), `LedgerApi.unknown_attempts`
  and `all_gifts`, `Guard.check`, `view_alerts`, `resend_statement`, `export_church_data`
  and `export_identities`, `Totals.export_cells`, `notify.alerts.officer_alerts` (keys and
  statuses only), and `web.qr` (the set-up QR code, drawn by a template).
  Fix round 2 (`build-notes/fix-round-2.md`) adds: `LedgerApi.never_confirmed_attempts`
  (the settle screen's charges closed "outcome never confirmed"; C2), `SchedulerApi.
  all_schedules` and `ReconcileApi.signoffs` (the church export; C5), `web.serve`
  (`python -m giving serve`: the only documented way to run the web process, no access
  log; I2-D4), and `AlertCode.LATE_MONEY_RECORDED` (C2). The ledger's late-success rule
  also takes money through a `not_sent` attempt of a `failed` gift (migration 0007;
  `ATTEMPT_TRANSITIONS` gains `not_sent -> succeeded`, made only by `move_gift`).
  Fix round 3 (`build-notes/fix-round-3.md`) adds: `LedgerApi.money_held` (money naming a
  gift was recorded as unmatched: never tried again; migration 0008's `gift_attempts_guard`
  refuses the attempt), `StuckKind.MONEY_HELD` and `AlertCode.MONEY_HELD` (item 1);
  `SchedulerApi.next_date_for_change` (the first date of new days; `change_schedule`
  refuses any other start date; item 2); `LedgerApi.paid_breakdown` now puts a payout's
  money in its arrival month (item 3); `Action.EXPLAIN_UNMATCHED_PAYMENT` (the steward's
  only, reason and fresh code), `DepositsApi.explain_payment`, `ReconcileApi.unmatched_line`
  and `recheck_payout`, `UnmatchedLine` (item 4).
- **Builds on** `giving.ops.compose` (the one composition root: `open_services` in the web
  process and the command line) and `giving.ops.settings` (the one settings module).
- **Must never:** make its own privacy decision; put a church id from a form into a query;
  reach the database except through the packages; send a redirect before `start` returned.

### I2 End-to-end and separation tests (`tests/`)

- **May call:** everything, through the app and `FakeProviderControl`.
- **Must never:** call the network; use real-looking data; skip a database test.

## Wiring

The order works top to bottom; there is no cycle. `tests/fixtures/real_stack.py` builds exactly
this (with `FakeProviderRegistry` and a buffer for the console).

```python
clock = SystemClock()  # core
pool = make_pool(config.database_url, max_size=pool_size_for(web_workers, job_workers))  # db
vault = LocalKeyVault.from_spec(env["GIVING_MASTER_KEYS"])  # P02
from giving.vault import seal, open_sealed, blind_index, first_church_keys  # P02

audit = AuditWriter(seal=seal)  # P10 (pass this one everywhere)
from giving.authz import decide  # P10, pure

tenancy = Tenancy(first_keys=first_church_keys(vault))  # P01 (decision 26: keys at creation)
givers = Givers()  # P02
ledger = Ledger(seal=seal, open_sealed=open_sealed)  # P03

factory = DefaultProviderFactory(
    vault=vault, open_sealed=open_sealed, audit=audit, clock=clock, fakes=None
)  # P04; tests: FakeProviderRegistry

links = BaseUrlLinks(config.public_base_url, slugs=SlugLookupFromTenancy(pool, tenancy))  # I1
notify_deps = NotifyDeps(
    givers=givers,
    ledger=ledger,
    tenancy=tenancy,
    decide=decide,
    seal=seal,
    open_sealed=open_sealed,
    links=links,
)
enqueue_email = Outbox(notify_deps)  # P11: one object, passed everywhere
delivery = Delivery(notify_deps, ConsoleSender(dev_stream), clock=clock, vault=vault)
statements = Statements(notify_deps, enqueue_email)

roles = Roles(audit=audit, vault=vault, enqueue_email=enqueue_email)  # P10 (steward alert)
accounts = ProviderAccounts(
    vault=vault, seal=seal, factory=factory, tenancy=tenancy, enqueue_email=enqueue_email
)  # P04 (reprobe needs tenancy and the outbox)
church_admin = ChurchAdmin(
    tenancy=tenancy,
    decide=decide,
    audit=audit,
    vault=vault,
    accounts=accounts,
    enqueue_email=enqueue_email,  # policy changes alert the officers
)  # P01

limiter = DbRateLimiter(blind_index=blind_index)  # P09
auth = AuthService(
    givers=givers,
    enqueue_email=enqueue_email,
    seal=seal,
    open_sealed=open_sealed,
    blind_index=blind_index,
    rate_limiter=limiter,
    audit=audit,
    vault=vault,
)

reconciler = Reconciler(
    pool=pool,
    clock=clock,
    providers=factory,
    enqueue_email=enqueue_email,
    vault=vault,
    audit=audit,
    tenancy=tenancy,
)  # P08
scheduler = Scheduler(
    SchedulerDeps(
        pool=pool,
        clock=clock,
        vault=vault,
        tenancy=tenancy,
        ledger=ledger,
        givers=givers,
        providers=factory,
        enqueue_email=enqueue_email,
    )
)  # P06
checkout = CheckoutService(
    tenancy=tenancy,
    givers=givers,
    ledger=ledger,
    scheduler=scheduler,
    reconcile=reconciler,
    providers=factory,
    enqueue_email=enqueue_email,
    vault=vault,
    return_urls=HttpsReturnUrls(config.public_base_url),
    reads=PgCheckoutReads(),
    pool=pool,  # start and expire_abandoned open their own transactions (R5)
)  # P05
webhooks = WebhookService(
    pool=pool,
    providers=factory,
    clock=clock,
    vault=vault,
    ledger=ledger,
    checkout=checkout,
    givers=givers,
    reconcile=reconciler,
    tenancy=tenancy,
    enqueue_email=enqueue_email,
    scheduler=scheduler,  # late failures go through record_failure (decision 7)
)  # P07
guard = Guard(pool=pool, audit=audit, vault=vault, givers=givers)  # P10
totals = Totals(pool=pool, ledger=ledger, audit=audit, vault=vault)  # P10
deposits = Deposits(pool=pool, reconcile=reconciler, audit=audit, vault=vault)  # P10

resealers = (
    *GIVER_RESEALERS,  # P02
    *auth.resealers(),  # P09
    *provider_resealers(seal=seal, open_sealed=open_sealed),  # P04
    *outbox_resealers(seal=seal, open_sealed=open_sealed),  # P11
    AckNoteResealer(seal=seal, open_sealed=open_sealed),  # P08
)
reindexers = (*GIVER_REINDEXERS, *auth.reindexers())  # P02, P09
```

Dependency graph (edges = "needs"): P10 → P02 (and P03, P08 for totals and deposits); P01 →
P10, P04, P02; P03 → P02; P04 → P02, P10; P11 → P01, P02, P03, P10, I1 (links); P09 → P02,
P11, P10; P08 → P04, P11, P03, P01; P06 → P01, P02, P03, P04, P11; P05 → P01, P02, P03, P04,
P06, P08, P11; P07 → P01, P02, P03, P04, P05, P06, P08, P11. No cycle: P10's totals and
deposits read P03 and P08 through their APIs, which do not depend on P10's totals.

Start-up: migrations 0001, 0002 and 0003 applied; both `service_switches` rows present; the `stripe`
logger at WARNING; `ConsoleSender`'s stream is not the program log; no transaction-mode pooler.

Per church (operator command, in order): `create_church` (`service_tx`; makes the first keys
in the same transaction) → invite the first user and grant `officer` (operator principal,
`role_grant`) → officer: profile, add the processor account (the endpoint address is shown),
register the webhook endpoint for `checkout.session.*`, `payment_intent.*`, `charge.*`,
`charge.dispute.*`, `refund.*`, `payment_method.*`, `payout.*`, set its secret, `church_admin.activate_processor(pool, tid, actor, account_id, at=)` (it
probes with no transaction open, R5) → `set_church_status(active)` (needs an active officer)
→ `set_church_switches(giving_enabled=True)`.

The program builds this graph in one place, `giving.ops.compose.build_services` (I1-ops,
`build-notes/i1-ops.md`), used by the web app (`web.app.create_app_from_env` through
`open_services`) and the command line alike; there is no other wiring (the web's own was
removed at the join, `build-notes/join-web-ops.md`). `real_stack.py` stays the test copy and
`tests/ops/test_settings_and_compose.py` keeps the two equal. `WebhookService(scheduler=)`
and `AuthService(vault=)` are required (migration 0004 follow-ups).

Jobs (I1; built as `giving.ops.jobs.JOBS`, whose cadences and church lists are the
authority), per church from `churches_for_jobs` (a church still `pending` that was never active
is skipped by every job that could touch money: lead decision at the integration) or, for the
two that only send what is queued, `churches_for_mail` (every church: a new church's first
officer needs a sign-in link):

| Job | Call | Churches | When |
|---|---|---|---|
| Daily run | `scheduler.run_day(tid, run_date=today in zone)` | `charging=True` | early morning church time |
| Resolver | `scheduler.resolve_unknown(tid)` | `charging=False` | every 10 minutes |
| Catch-up | `webhooks.catch_up(tid)` | `charging=False` | hourly and at start-up |
| Abandoned pages | `checkout.expire_abandoned(tid, at=)` | `charging=False` | at least hourly |
| Payouts | `reconciler.pull_payouts(tid, since=today - 40 days)` | `charging=False` | daily |
| Self-check | `reconciler.self_check(tid)` | `charging=False` | daily, after payouts |
| Outbox | `delivery.deliver_due(pool, tid)` | `churches_for_mail` (all, pending too) | every few minutes |
| Sign-in queue | `auth.process_sign_in_requests(conn, ...)` | `churches_for_mail` | every minute |
| Sessions | `auth.purge_expired(conn, at=)` | all | daily |
| Totals | `totals.publish_snapshot(conn, year=, ...)` | `charging=False` | daily |
| Re-probe | `accounts.reprobe(pool, tid, account_id, at=)` (no transaction open, R5) | `charging=True` | daily and at start-up |
| Audit chain | `verify_chain(...)`; weekly `AUDIT_DIGEST` | all | daily / weekly |
| Statements | `statements.issue_year`, `reissue_for_giver` | `charging=False` | January / daily |
| Rotation | `rotate_seal_key` → `reseal_all(resealers)`; `rotate_index_key(reindexers)` (the wiring above) | on demand | |

Route-level (I1): the webhook route reads raw bytes, caps the body, looks at
`WEBHOOK_PER_CHURCH` and `WEBHOOK_PER_ADDRESS` first without counting (`RateLimiter.allows`;
a full one is 429 before anything is verified), then counts only posts that were not
correctly signed (400 and 404), and answers 400 and 404 with identical bodies; the return page counts `RETURN_PAGE_PER_ADDRESS` and shows thanks only for
`ReturnOutcome.COMPLETED`; the session cookie is `HttpOnly; Secure; SameSite=Lax;
Path=/c/<slug>`; a sign-in link GET never redeems; per-address limits key IPv6 by /64
(`address_key`).
