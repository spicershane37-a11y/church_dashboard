# 0020. Choices made while building the foundations (Phase 0)

Status: Accepted with changes, 2026-12-05, after the adversarial Phase 0 review
(`docs/build-notes/phase0-review.md`). Replaced in part: item 1 (a tenant transaction now
reads its own church row and the switches) by 0026; item 12 (plain authorization text) by
0024; item 13's JSON blobs by 0023; item 21 (Python 3.12) by 0021. Extended: items 3 and
18 by 0028; items 6, 7 and 11 by 0025; item 10 by 0031; item 20 by 0029. Everything else
stands.

## Context

BUILD.md sections 4 and 5 give indicative signatures and the list of tables and rules, and
leave exact names, types and some mechanisms to Phase 0. These are the choices made, with
the reason for each. Where a choice is stricter than BUILD.md, it says so.

## Decision

**Separation**

1. Two settings, both set only by `giving.db.tx`: `app.tenant_id` and `app.scope`
   (`tenant` or `service`). Church tables: policy `tenant_id = app_tenant_id()`, where
   `app_tenant_id()` is `nullif(current_setting('app.tenant_id', true), '')::uuid`, for all
   commands. Global tables (`tenants`, `service_switches`): visible only when `app.scope` is
   `service` and no church is set. So `tenant_tx` cannot see the global tables and
   `service_tx` cannot see church tables. `schema_migrations` has row security enabled but
   not forced, so the runner (its owner) can use it; `giving_app` sees it only in
   `service_tx`.
2. References between church tables are composite `(tenant_id, id)` foreign keys. Foreign key
   checks are not subject to row security, so a plain `giver_id` reference could point at
   another church's giver.
3. The pool refuses a login that is a superuser, has BYPASSRLS, or owns tables. A source
   scan fails the build if anything outside `giving.db` mentions `app.tenant_id`,
   `app.scope`, `set_config`, `set role` and similar.
4. The migration revokes `TEMPORARY` on the database from `PUBLIC` and `CREATE` on the
   schema; trigger functions that query tables fix their `search_path` and qualify table
   names. A temporary table could otherwise shadow `payouts` inside the sign-off trigger.
5. The roles are created by `giving.db.bootstrap` (not by the migration, which runs as the
   unprivileged owner). Both roles are `NOINHERIT` and neither is a member of the other.

**Integrity**

6. The gift status machine (`contracts.ledger.GIFT_TRANSITIONS`) is enforced by a trigger
   whose table is generated from the contract; a test compares the two. `succeeded` and
   `cancelled` are final. A failed gift stays `failed` while retries are attempted; a retry
   result moves it on.
7. `succeeded_at` is set exactly when the status is `succeeded` (a check), and once set the
   trigger freezes `amount_cents`, `fee_cover_cents`, `fund_id`, `giver_id`, and also
   `succeeded_at`, `effective_date` and `payment_ref` (stricter than BUILD.md). A gift
   cannot be inserted as `succeeded`, and gifts are never deleted.
8. Append-only, by trigger and by grants: `gift_events`, `adjustments`, `audit_log`,
   `month_signoffs` (stricter than BUILD.md for the last two), `authorizations` (revoking
   once is the only change), `statements` (recording `sent_at` once is the only change).
   `TRUNCATE` is refused on all of them and on `gifts`.
9. `provider_accounts`: an `active` row must have probed capabilities with all four
   money-moving flags `false`, `key_kind` `restricted`, a probe time, and `livemode`
   matching `mode`. This applies in **test mode too** (BUILD.md names live mode). A missing
   key counts as unsafe. One active account per church.
10. The month sign-off trigger refuses while any payout arriving that month is `pending` or
    `mismatch`.
11. `gift_attempts.idempotency_key` must equal `gift-<gift id>-attempt-<n>`
    (`contracts.ledger.idempotency_key_for`), and is globally unique.
12. `authorizations.text_sha256` must equal the SHA-256 of `text_shown` (a check).

**Audit chain**

13. The database computes `seq`, `prev_hash` and `hash` in a trigger, under a per-church
    advisory lock, exactly as `contracts.audit` defines them; a supplied value must match.
    `data` is stored as canonical JSON text (not `jsonb`) so the hashed bytes are exactly the
    stored bytes. The writer (P10) inserts and reads back with `RETURNING`; the verifier
    recomputes with `contracts.audit.audit_hash`.

**Shapes**

14. Timestamp columns have no defaults; the program passes times from its `Clock`. The only
    exception is the two seed rows of `service_switches`, written by the migration itself.
15. Each `*_sealed` column holds `contracts.vault.Sealed.encode()` bytes. Data keys come in
    two families, `seal` and `index`; `givers` and `users` record which index key version
    made `email_bidx`, so rotation can re-index.
16. Card funding is `debit`, `credit` or `unknown`; Stripe's `prepaid` is recorded as
    `unknown`.
17. Retry spacing (not fixed by PLAN 4.2): bank gifts retry only for insufficient funds,
    3 then 5 days after each failure; cards retry soft declines 1, 3 and 5 days after each
    failure. Codes in `BLOCKS_PAYMENT_METHOD` are never retried and block the method.
18. Roles: `officer` is not a row in PLAN 5.3; it is given the running of the church's
    giving (settings, funds, users, processor, switches, sign-off, rate state, the audit log
    summary) and totals, never individual records. `export_church_data` is granted to nobody
    by default. Reviewers hold nothing until the church enables them.

**Tooling**

19. The package is not installed; pytest and mypy put `src/` on the path. This keeps a build
    backend out of the dependency list.
20. pip-tools (to lock) and pre-commit (optional hooks) are used as tools, not locked as
    dependencies, because D6 does not list them.
21. The lock files are resolved on Python 3.13 and CI runs 3.13; `requires-python` stays
    `>=3.12` as D3 says, but 3.12 is not tested.
22. Coverage fails under 100% for the whole of `src/` today (everything that exists is
    covered), and `core/` and `db/` are also checked on their own.

## Consequences

Phase 1 builders work against these exact names. Anything here that Fable changes must be
changed before Phase 1 starts, because the contracts and schema are then frozen.
