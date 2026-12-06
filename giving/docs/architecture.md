# Architecture

How it is built: the parts, the path a gift takes, and where churches are kept apart.
**Status:** every part below is built and tested, on a pretend processor only (`FakeProvider`);
nothing has run against real Stripe (`docs/dev/verify-with-stripe.md`). Not ready for real
money: an outside human review (Gate A) comes first, and the program refuses live keys until
then (ADR 0041). This page is updated with each change.

## The rule in one sentence

Money goes from the giver, through the church's own Stripe account, to the church's bank.
This program only tells the church's Stripe account what to charge, and writes down what
happened. Its key cannot refund, pay out, transfer or change the bank account.

## The parts

```
src/giving/
  core/        money (whole cents), clock, ids, errors, configuration
  db/          connection pool, tenant_tx, service_tx, migrations, roles (app, owner, backup)
  contracts/   the interfaces and data types between packages
  tenancy/     churches, settings, policy, limits, off switches            P01
  vault/       key vault, sealing, blind indexes, key rotation, key check  P02
  givers/      giver records and identity                                  P02
  ledger/      funds, gifts, attempts, the status machine, adjustments     P03
  providers/   StripeProvider, FakeProvider, the capability probe, keys    P04
  checkout/    one-time and set-up checkout, cover the fee                 P05
  scheduler/   recurring schedules, the daily run, retries, unknowns       P06
  webhooks/    receive, verify, de-duplicate and apply processor events    P07
  reconcile/   payouts, matching to the cent, sign-off, rate check         P08
  auth/        sign-in links, sessions, authenticator codes, step-up      P09
  authz/       the one place that decides who may see what                 P10
  audit/       the hash-chained record of who did what                     P10
  notify/      email outbox, receipts, notices, statements                 P11
  web/         the pages, the webhook address, the practice payment page
  ops/         settings, the one wiring, the jobs, the operator's commands, backup and
               restore, practice mode (ops.trial), off switches, health
migrations/    numbered SQL files: 0001 the schema, then one file per later change
```

`FakeProvider` ships in `src/` on purpose: it is the pretend processor of practice mode
(`GIVING_ENVIRONMENT=trial`, `docs/self-host/trial.md`). Only that mode builds it; in every
other mode a pretend account refuses to open, and a database remembers which mode it was first
opened in (`ops.installation`).

```
```

Packages depend on `core`, `db` and `contracts`, and on each other only through the
interfaces in `contracts`. The interfaces and the schema are frozen after Phase 0.

## The path of a one-time gift

1. The giver picks an amount and fund on the church's page. The `ledger` writes a `gifts`
   row with status `created` **before** anything is asked of Stripe.
2. `checkout` asks the `PaymentProvider` for a hosted checkout page and sends the giver
   there. Card and bank numbers never touch this program.
3. Stripe sends a signed event. `webhooks` verifies the signature on the raw body, records
   the event id (never the body), fetches the object from Stripe, and the `ledger` moves the
   gift through the status machine (`contracts.ledger.GIFT_TRANSITIONS`), writing a
   `gift_events` row in the same transaction.
4. `notify` queues a receipt in the outbox. In this build nothing leaves the machine.
5. Stripe pays the church's bank. `reconcile` matches every payout line to a gift or
   adjustment, to the cent.

A recurring gift adds: the giver's authorization (the exact wording, stored with its hash);
a saved payment method; one `gifts` row per due date (the database refuses a second); one
`gift_attempts` row per try, written before the charge, whose idempotency key is derived
from the row so a crash never charges twice; and the `unknown` state for a charge whose
result we could not learn, resolved by asking Stripe, never by retrying.

## Where churches are kept apart

- Every church table has `tenant_id`. **Row-level security is enabled and forced** on every
  table. The program logs in as `giving_app`, which owns nothing, is not a superuser and
  cannot bypass row security. `giving_owner` owns the tables and runs migrations only.
- `tenant_tx(pool, tenant_id)` sets `app.tenant_id` for one transaction with
  `set_config(..., true)`. Every church table's policy is
  `tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid`. **With no church
  set, every church table is empty and refuses writes.**
- The global tables (`tenants`, `service_switches`, `schema_migrations`,
  `rate_buckets_global`, `job_state`, `master_key_checks`, `installation`) are visible only
  inside `service_tx`, which sets no church, so it cannot see any church's rows
  (`service_switches` can be read anywhere).
- Backups use a third login, `giving_backup`, that may read every row (BYPASSRLS) and write
  nothing; the program refuses to run as it (`docs/self-host/backup-restore.md`).
- References between church tables are composite `(tenant_id, id)` foreign keys, so a row
  can never point at another church's row.
- The pool refuses a login that could bypass any of this (superuser, BYPASSRLS, table owner).
- Tests prove each point: `tests/tenancy/`.

## Where the rules live in the database

Beyond separation, the migrations enforce (0001 first, later files adding to it): positive amounts; one gift per schedule and date;
the gift status machine; a succeeded gift's money facts never change; append-only tables
(gift events, adjustments, the audit log, month sign-offs, authorizations except revoking
once, statements except recording when sent); a month cannot be signed off while a payout in
it is unchecked or mismatched; an active processor account must hold a restricted key that
cannot move money; the audit log's sequence and hash chain.

See `docs/adr/` for why each choice was made.
